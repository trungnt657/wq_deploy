from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Query, Request
import logging
from contextlib import asynccontextmanager
import os
import pandas as pd
import asyncio
from typing import Dict, Any, List, Optional, Tuple
from datetime import timezone, datetime, timedelta
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from collections import defaultdict
import traceback
from pytz import timezone as pytz_timezone
from cachetools import TTLCache
import time
import re
import threading
from dataclasses import dataclass, field

from xgboost_service import process_timeseries_data, forecast, initialize_forecasting_service
from network import tb_tenant_login, tb_get_timeseries, tb_logout, tb_get_all_devices

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Define Timezone for Asia/Bangkok
bangkok_tz = pytz_timezone('Asia/Bangkok')

# Caching for time-series data (TTL: 600 seconds)
cache = TTLCache(maxsize=100, ttl=600)

# Global device mappings (initialized at startup)
DEVICE_NAME_MAPPING: Dict[str, str] = {}  # device_name -> device_id
DEVICE_POOL_MAPPING: Dict[int, str] = {}  # pool_number -> device_id

# Track active connections for monitoring
active_connections: Dict[str, List[WebSocket]] = defaultdict(list)

# ==================== Global Variables ====================
# WebSocket configuration
POLL_INTERVAL_SEC = 10
HISTORY_POINTS = 10
MAX_BUFFER_SIZE = 10

# Prediction cache settings
PREDICTION_CACHE_TTL = 300  # 5 minutes
PREDICTION_UPDATE_INTERVAL = 60  # Update every 60 seconds

# Metrics configuration
METRICS: List[Dict[str, Any]] = [
    {"key": "pH", "label": "pH Level", "unit": "", "group": "pH", "min": 6, "max": 9},
    {"key": "temperature", "label": "Temperature", "unit": "°C", "group": "Temperature", "min": 20, "max": 35},
    {"key": "salinity", "label": "Salinity", "unit": "ppt", "group": "Salinity", "min": 0, "max": 40},
    {"key": "DO", "label": "Dissolved Oxygen", "unit": "mg/L", "group": "Dissolved Oxygen", "min": 0, "max": 15},
    {"key": "turbidity", "label": "Turbidity", "unit": "NTU", "group": "Turbidity", "min": 0, "max": 100},
]

# ==================== Prediction Cache ====================

@dataclass
class CachedPrediction:
    """Container for cached prediction data"""
    data: List[Dict[str, Any]]
    timestamp: float = field(default_factory=time.time)
    entity_id: str = ""
    
    def is_expired(self, ttl: int = PREDICTION_CACHE_TTL) -> bool:
        return (time.time() - self.timestamp) > ttl


class PredictionCache:
    """Thread-safe prediction cache with automatic updates"""
    
    def __init__(self):
        self.cache: Dict[str, CachedPrediction] = {}
        self.lock = threading.Lock()
        self.update_task: Optional[asyncio.Task] = None
        self.is_running = False
    
    def get(self, entity_id: str) -> Optional[List[Dict[str, Any]]]:
        """Get cached prediction if not expired"""
        with self.lock:
            cached = self.cache.get(entity_id)
            if cached and not cached.is_expired():
                logger.debug(f"Cache HIT for {entity_id}")
                return cached.data
            logger.debug(f"Cache MISS for {entity_id}")
            return None
    
    def set(self, entity_id: str, data: List[Dict[str, Any]]):
        """Store prediction in cache"""
        with self.lock:
            self.cache[entity_id] = CachedPrediction(data=data, entity_id=entity_id)
            logger.debug(f"Cached prediction for {entity_id}")
    
    def clear(self, entity_id: Optional[str] = None):
        """Clear cache for specific entity or all"""
        with self.lock:
            if entity_id:
                self.cache.pop(entity_id, None)
                logger.info(f"Cleared cache for {entity_id}")
            else:
                self.cache.clear()
                logger.info("Cleared all prediction cache")
    
    def get_all_entities(self) -> List[str]:
        """Get list of all cached entity IDs"""
        with self.lock:
            return list(self.cache.keys())


# Global prediction cache instance
prediction_cache = PredictionCache()

# ==================== Helper Functions ====================

def extract_pool_number(pool_str: str) -> int:
    """Extract pool number from various pool string formats"""
    try:
        if "_" in pool_str:
            return int(pool_str.split("_")[-1])
        return int(pool_str)
    except (ValueError, IndexError):
        raise HTTPException(status_code=400, detail=f"Invalid pool format: '{pool_str}'. Use format 'pool_1', '1', etc.")


def validate_pool_number(pool_num: int) -> int:
    """Validate pool number is in allowed range"""
    if pool_num not in range(1, 11):  # Support pools 1-10
        raise HTTPException(status_code=400, detail=f"Invalid pool number: {pool_num}. Must be between 1 and 10.")
    return pool_num


def _entity_for_pool_int(pool_int: int) -> Optional[str]:
    """Get ThingsBoard entity ID for pool number"""
    return DEVICE_POOL_MAPPING.get(pool_int)


def _entity_for_device_name(device_name: str) -> Optional[str]:
    """Get ThingsBoard entity ID for device name (direct lookup)"""
    return DEVICE_NAME_MAPPING.get(device_name)


def get_entity_id(identifier: str) -> Optional[str]:
    """
    Flexible entity ID resolver. Supports:
    - Pool numbers: "1", "2", "3", "pool_1", "pool_2"
    - Direct device names: "Sensor Alpha", "Tank A"
    """
    # Try as pool number first
    try:
        pool_int = validate_pool_number(extract_pool_number(identifier))
        entity_id = _entity_for_pool_int(pool_int)
        if entity_id:
            return entity_id
    except HTTPException:
        pass  # Not a valid pool number, try as device name
    
    # Try as direct device name
    entity_id = _entity_for_device_name(identifier)
    if entity_id:
        return entity_id
    
    return None


def adjust_to_timezone(dt: datetime) -> str:
    """Convert datetime to Bangkok timezone and return ISO format"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(bangkok_tz).isoformat()


def metric_keys(requested: Optional[List[str]] = None) -> List[str]:
    """Get metric keys, filtered by requested list if provided"""
    all_keys = [m["key"] for m in METRICS]
    if requested:
        return [k for k in requested if k in all_keys]
    return all_keys


def metric_groups() -> List[Dict[str, Any]]:
    """Get unique metric groups"""
    groups = {}
    for m in METRICS:
        group_name = m["group"]
        if group_name not in groups:
            groups[group_name] = {
                "name": group_name,
                "min": m.get("min", 0),
                "max": m.get("max", 100)
            }
    return list(groups.values())


def _rows_to_records(df: pd.DataFrame, keys: List[str]) -> List[Dict[str, Any]]:
    """Convert DataFrame rows to JSON records"""
    records = []
    for _, row in df.iterrows():
        record = {}
        if "date" in df.columns:
            record["date"] = adjust_to_timezone(row["date"])
        for key in keys:
            if key in df.columns:
                val = row[key]
                # Handle NaN and inf values
                if pd.isna(val) or val in [float('inf'), float('-inf')]:
                    record[key] = None
                else:
                    record[key] = float(val)
        records.append(record)
    return records


def create_pool_mapping(devices: Dict[str, str], pattern: str = "pool") -> Dict[int, str]:
    """
    Create pool number to device ID mapping from device names.
    
    Args:
        devices: Dictionary of device names to IDs
        pattern: Optional pattern to filter devices (default: "pool")
    
    Returns:
        Dictionary mapping pool numbers to device IDs
    """
    pool_mapping = {}
    
    for device_name, device_id in devices.items():
        device_name_lower = device_name.lower()
        
        # If pattern exists in name, try to extract number
        if pattern and pattern.lower() in device_name_lower:
            match = re.search(r'(\d+)', device_name)
            if match:
                pool_num = int(match.group(1))
                if 1 <= pool_num <= 10:  # Support up to 10 pools
                    pool_mapping[pool_num] = device_id
                    logger.info(f"Mapped '{device_name}' to pool {pool_num}")
    
    return pool_mapping


def initialize_device_mapping(use_pattern: bool = True, pattern: str = "pool") -> Tuple[Dict[str, str], Dict[int, str]]:
    """
    Initialize device mapping at startup.
    
    Args:
        use_pattern: If True, extract pool numbers from names. If False, use direct names only.
        pattern: Pattern to search for when use_pattern=True
    
    Returns:
        Tuple of (name_to_id_mapping, pool_to_id_mapping)
    """
    try:
        client = tb_tenant_login()
        if client:
            # Get all devices
            all_devices = tb_get_all_devices(client)
            
            # Create pool mapping if pattern matching is enabled
            pool_mapping = {}
            if use_pattern:
                pool_mapping = create_pool_mapping(all_devices, pattern)
            
            tb_logout(client)
            
            logger.info(f"Successfully initialized device mappings:")
            logger.info(f"  - Total devices: {len(all_devices)}")
            logger.info(f"  - Mapped pools: {len(pool_mapping)}")
            
            return all_devices, pool_mapping
            
    except Exception as e:
        logger.error(f"Failed to fetch device mapping: {e}")
    
    # Fallback to empty mappings
    logger.warning("Using empty device mapping (fallback)")
    return {}, {}

# ==================== Background Prediction Tasks ====================
async def update_prediction_for_device(entity_id: str, device_name: str):
    """Update prediction cache for a single device"""
    try:
        client = tb_tenant_login()
        if not client:
            logger.warning(f"Failed to login for prediction update: {device_name}")
            return
        
        keys = ["pH", "temperature", "salinity", "DO", "turbidity"]
        data = tb_get_timeseries(client, entity_type="DEVICE", entity_id=entity_id, keys=keys)
        
        if data:
            df = process_timeseries_data(data)
            if not df.empty and len(df) >= 3:
                df = df.tail(64)
                forecast_df = forecast(df)
                
                if not forecast_df.empty:
                    # Calculate timestamps for predictions
                    last_date = df['date'].max()
                    delta = df['date'].iloc[-1] - df['date'].iloc[-2] if len(df) > 1 else timedelta(hours=1)
                    forecast_start = last_date + delta
                    
                    forecast_data = forecast_df.to_dict(orient="records")
                    for i, record in enumerate(forecast_data):
                        forecast_time = forecast_start + (delta * i)
                        record['date'] = adjust_to_timezone(forecast_time)
                    
                    # Cache the prediction
                    prediction_cache.set(entity_id, forecast_data)
                    logger.info(f"Updated prediction cache for {device_name} ({entity_id})")
        
        tb_logout(client)
        
    except Exception as e:
        logger.error(f"Error updating prediction for {device_name}: {e}")


async def periodic_prediction_updater():
    """Background task that periodically updates predictions for all devices"""
    logger.info("Starting periodic prediction updater")
    
    while prediction_cache.is_running:
        try:
            # Update predictions for all mapped devices
            update_tasks = []
            
            # Update pool devices
            for pool_num, entity_id in DEVICE_POOL_MAPPING.items():
                task = update_prediction_for_device(entity_id, f"Pool {pool_num}")
                update_tasks.append(task)
            
            # Also update any device that has been requested (in cache)
            for entity_id in prediction_cache.get_all_entities():
                if entity_id not in DEVICE_POOL_MAPPING.values():
                    # Find device name
                    device_name = next((name for name, eid in DEVICE_NAME_MAPPING.items() if eid == entity_id), entity_id)
                    task = update_prediction_for_device(entity_id, device_name)
                    update_tasks.append(task)
            
            # Run all updates concurrently
            if update_tasks:
                await asyncio.gather(*update_tasks, return_exceptions=True)
                logger.info(f"Completed prediction update cycle for {len(update_tasks)} devices")
            
            # Wait before next update
            await asyncio.sleep(PREDICTION_UPDATE_INTERVAL)
            
        except Exception as e:
            logger.error(f"Error in periodic prediction updater: {e}")
            await asyncio.sleep(30)  # Wait a bit before retrying
    
    logger.info("Periodic prediction updater stopped")


# ==================== Lifecycle Management ====================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan context manager for startup/shutdown"""
    # Startup
    logger.info("=== Hệ thống quản lý chất lượng nước ===")
    
    try:
        # Initialize forecasting service
        assets_path = os.path.join(os.getcwd(), "production_assets")
        initialize_forecasting_service(assets_path)
        
        # Initialize device mappings
        global DEVICE_NAME_MAPPING, DEVICE_POOL_MAPPING
        DEVICE_NAME_MAPPING, DEVICE_POOL_MAPPING = initialize_device_mapping()
        
        # Start background prediction updater
        prediction_cache.is_running = True
        prediction_cache.update_task = asyncio.create_task(periodic_prediction_updater())
        
        logger.info("=== Service startup complete ===")
        
    except Exception as e:
        logger.error(f"Error during startup: {e}")
        raise
    
    yield
    
    # Shutdown
    logger.info("=== Shutting down service ===")
    
    # Stop background tasks
    prediction_cache.is_running = False
    if prediction_cache.update_task:
        prediction_cache.update_task.cancel()
        try:
            await prediction_cache.update_task
        except asyncio.CancelledError:
            pass
    
    # Clear caches
    prediction_cache.clear()
    cache.clear()
    
    logger.info("=== Shutdown complete ===")

# ==================== FastAPI Application ====================

app = FastAPI(
    title="Hệ thống quản lý chất lượng nước",
    description="An API to fetch and forecast water quality data from ThingsBoard with dynamic device discovery.",
    version="2.0.0",
    root_path="/trung",
    lifespan=lifespan
)

templates = Jinja2Templates(directory="templates")


# ==================== API Endpoints ====================

@app.get("/")
def root():
    """Root endpoint with API information"""
    return {
        "message": "Hệ thống quản lý chất lượng nước API",
        "version": "2.0.0",
        "endpoints": {
            "dashboard": "/dashboard/vstring/{pool_or_device_name}",
            "get_data": "/get/vstring/{pool_or_device_name}",
            "predict": "/predict/vstring/{pool_or_device_name}",
            "websocket": "/ws/{pool_or_device_name}",
            "health": "/health",
            "devices": "/admin/devices",
            "refresh": "/admin/refresh-devices",
            "resolve": "/admin/resolve/{identifier}"
        },
        "total_devices": len(DEVICE_NAME_MAPPING),
        "mapped_pools": list(DEVICE_POOL_MAPPING.keys()),
        "available_metrics": [m["key"] for m in METRICS]
    }


@app.get("/health")
def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "active_connections": {pool: len(conns) for pool, conns in active_connections.items()},
        "metrics_count": len(METRICS),
        "total_devices": len(DEVICE_NAME_MAPPING),
        "mapped_pools": len(DEVICE_POOL_MAPPING),
        "version": "2.0.0"
    }

# ==================== Data Endpoints ====================

@app.get('/get/vstring/{pool}')
async def get_timeseries(pool: str):
    """
    Get timeseries data for a pool or device.
    Supports both pool numbers (1, 2, 3) and direct device names.
    """
    client = None
    try:
        entity_id = get_entity_id(pool)
        
        if not entity_id:
            raise HTTPException(
                status_code=404,
                detail=f"No device found for identifier '{pool}'. Available devices: {list(DEVICE_NAME_MAPPING.keys())}"
            )

        client = tb_tenant_login()
        if client is None:
            raise HTTPException(status_code=500, detail="Failed to login to ThingsBoard")

        keys = ["DO", "pH", "temperature", "salinity", "turbidity"]
        data = tb_get_timeseries(client, entity_type="DEVICE", entity_id=entity_id, keys=keys)

        if not data:
            raise HTTPException(status_code=404, detail="No data found")

        df = process_timeseries_data(data)
        if df.empty:
            raise HTTPException(status_code=404, detail="No processable data found")

        result = df.to_dict(orient="records")
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Unexpected error in get_timeseries for {pool}: {traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Internal server error")
    finally:
        if client:
            try:
                tb_logout(client)
            except Exception as e:
                logging.warning(f"Error during ThingsBoard logout: {e}")


@app.get('/predict/vstring/{pool}')
def predict_timeseries(pool: str, force_refresh: bool = Query(False, description="Force refresh prediction cache")):
    """
    Fetches time-series data for a given pool/device from ThingsBoard,
    generates a forecast, and returns the prediction with correct timestamps.
    Supports both pool numbers and direct device names.
    Uses caching to improve performance and stability.
    """
    client = None
    try:
        entity_id = get_entity_id(pool)
        
        if not entity_id:
            raise HTTPException(
                status_code=404,
                detail=f"No device found for identifier '{pool}'. Available devices: {list(DEVICE_NAME_MAPPING.keys())}"
            )
        
        # Try to get from cache first (unless force refresh)
        if not force_refresh:
            cached_prediction = prediction_cache.get(entity_id)
            if cached_prediction:
                logger.info(f"Returning cached prediction for {pool}")
                return cached_prediction

        # If not in cache or force refresh, generate new prediction
        client = tb_tenant_login()
        if client is None:
            raise HTTPException(status_code=500, detail="Failed to login to ThingsBoard")

        # Fetch the time-series data
        keys = ["pH", "temperature", "salinity", "DO", "turbidity"]
        data = tb_get_timeseries(client, entity_type="DEVICE", entity_id=entity_id, keys=keys)
        if not data:
            raise HTTPException(status_code=404, detail="No data found")

        df = process_timeseries_data(data)
        if df.empty:
            raise HTTPException(status_code=404, detail="Data processing failed")

        # Take last 64 records for forecasting
        df = df.tail(64)

        forecast_df = forecast(df)
        if forecast_df.empty:
            raise HTTPException(status_code=500, detail="Forecasting produced no data")

        forecast_data = forecast_df.to_dict(orient="records")

        if forecast_data:
            # Get the last date from the actual dataset
            last_date = df['date'].max()

            # Calculate the delta between the last two data points
            delta = df['date'].iloc[-1] - df['date'].iloc[-2] if len(df) > 1 else timedelta(hours=1)

            # Starting forecast time should be the last date from actual data + delta
            forecast_start = last_date + delta

            # Loop through each forecast record and adjust its timestamp
            for i, record in enumerate(forecast_data):
                forecast_time = forecast_start + (delta * i)
                record['date'] = adjust_to_timezone(forecast_time)
            
            # Cache the result
            prediction_cache.set(entity_id, forecast_data)
            logger.info(f"Generated and cached new prediction for {pool}")
            
            return forecast_data
        else:
            raise HTTPException(status_code=500, detail="Forecasting failed to produce any data")
            
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Unexpected error in predict_timeseries for {pool}: {traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Internal server error")
    finally:
        if client:
            try:
                tb_logout(client)
            except Exception as e:
                logging.warning(f"Error during ThingsBoard logout: {e}")


# ==================== WebSocket Functions ====================

async def _fetch_latest_df(entity_id: str, selected_keys: List[str]) -> pd.DataFrame:
    """Fetch latest data from ThingsBoard for WebSocket streaming"""
    try:
        client = tb_tenant_login()
        if not client:
            return pd.DataFrame()
        
        data = tb_get_timeseries(client, entity_type="DEVICE", entity_id=entity_id, keys=selected_keys)
        tb_logout(client)
        
        if data:
            df = process_timeseries_data(data)
            return df
        return pd.DataFrame()
    except Exception as e:
        logger.error(f"Error fetching latest data: {e}")
        return pd.DataFrame()


@app.websocket("/ws/{pool}")
async def ws_pool_stream(websocket: WebSocket, pool: str):
    """
    WebSocket endpoint for real-time data streaming.
    Supports both pool numbers and direct device names.
    """
    pool_key = pool
    try:
        await websocket.accept()

        # Safely track connections
        conns = active_connections.setdefault(pool_key, [])
        conns.append(websocket)
        logger.info(f"WebSocket connected for {pool_key}. Active: {len(conns)}")

        # Parse query params
        keys_raw = websocket.query_params.get("keys")
        requested = keys_raw.split(",") if keys_raw else None

        # Resolve entity ID
        entity_id = get_entity_id(pool)
        if not entity_id:
            if websocket.client_state.name == "CONNECTED":
                await websocket.send_json({
                    "type": "error",
                    "message": f"No device found for '{pool}'",
                    "available_devices": list(DEVICE_NAME_MAPPING.keys()),
                    "available_pools": list(DEVICE_POOL_MAPPING.keys())
                })
                await websocket.close(code=1008)
            return

        selected_keys = metric_keys(requested)
        if not selected_keys:
            if websocket.client_state.name == "CONNECTED":
                await websocket.send_json({"type": "error", "message": "No valid metric keys requested"})
                await websocket.close(code=1008)
            return

        try:
            df = await _fetch_latest_df(entity_id, selected_keys)
            if df.empty:
                if websocket.client_state.name == "CONNECTED":
                    await websocket.send_json({"type": "error", "message": "No data available for this device"})
                    await websocket.close(code=1000)
                logger.warning(f"No initial data for device {pool}")
                return

            hist = df.tail(HISTORY_POINTS).copy()
            history_records = _rows_to_records(hist, selected_keys)
            if websocket.client_state.name == "CONNECTED":
                await websocket.send_json({"type": "history", "data": history_records})
                await websocket.send_json({"type": "status", "message": f"Streaming started for {pool}"})
            logger.info(f"Sent {len(history_records)} historical points for {pool}")

            last_ts = df["date"].iloc[-1]
            empty_streak = 0
            
            while True:
                await asyncio.sleep(POLL_INTERVAL_SEC)

                try:
                    df_new = await _fetch_latest_df(entity_id, selected_keys)
                    if df_new.empty:
                        empty_streak += 1
                        continue

                    empty_streak = 0
                    df_inc = df_new[df_new["date"] > last_ts] if last_ts is not None else df_new.tail(1)
                    if not df_inc.empty:
                        new_records = _rows_to_records(df_inc, selected_keys)
                        if websocket.client_state.name == "CONNECTED":
                            for record in new_records:
                                await websocket.send_json({"type": "point", "data": record})
                        else:
                            logger.warning("WebSocket not connected; stopping.")
                            return
                        last_ts = df_new["date"].iloc[-1]

                except WebSocketDisconnect:
                    logger.warning(f"WebSocket disconnected unexpectedly for {pool}")
                    break
                except Exception as e:
                    logger.error(f"Error in polling loop for {pool}: {e}")
                    if websocket.client_state.name == "CONNECTED":
                        await websocket.send_json({"type": "error", "message": f"Data fetch error: {str(e)}"})

        except Exception:
            logger.error(f"Error setting up WebSocket for {pool}: {traceback.format_exc()}")
            if websocket.client_state.name == "CONNECTED":
                await websocket.send_json({"type": "error", "message": "Setup error"})
                await websocket.close(code=1011)

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected for {pool_key}")
    except Exception:
        logger.error(f"Unexpected WebSocket error for {pool_key}: {traceback.format_exc()}")
        try:
            if websocket.client_state.name == "CONNECTED":
                await websocket.send_json({"type": "error", "message": "Server error"})
                await websocket.close(code=1011)
        except:
            pass
    finally:
        conns = active_connections.get(pool_key, [])
        if websocket in conns:
            conns.remove(websocket)
        if not conns:
            active_connections.pop(pool_key, None)
        logger.info(f"Cleaned up WebSocket for {pool_key}")


# ==================== Admin Endpoints ====================

@app.get("/admin/cache/status")
def cache_status():
    """Get prediction cache status"""
    cache_info = []
    for entity_id in prediction_cache.get_all_entities():
        cached = prediction_cache.cache.get(entity_id)
        if cached:
            device_name = next((name for name, eid in DEVICE_NAME_MAPPING.items() if eid == entity_id), entity_id)
            age = time.time() - cached.timestamp
            cache_info.append({
                "device": device_name,
                "entity_id": entity_id,
                "age_seconds": int(age),
                "expires_in": int(max(0, PREDICTION_CACHE_TTL - age)),
                "is_expired": cached.is_expired()
            })
    
    return {
        "total_cached": len(cache_info),
        "cache_ttl": PREDICTION_CACHE_TTL,
        "update_interval": PREDICTION_UPDATE_INTERVAL,
        "background_task_running": prediction_cache.is_running,
        "entries": cache_info
    }


@app.post("/admin/cache/clear")
def clear_cache(entity_id: Optional[str] = None):
    """Clear prediction cache"""
    prediction_cache.clear(entity_id)
    if entity_id:
        return {"message": f"Cleared cache for {entity_id}"}
    return {"message": "Cleared all prediction cache"}


@app.post("/admin/cache/refresh/{pool}")
async def refresh_prediction_cache(pool: str):
    """Manually refresh prediction cache for a device"""
    entity_id = get_entity_id(pool)
    if not entity_id:
        raise HTTPException(
            status_code=404,
            detail=f"No device found for identifier '{pool}'"
        )
    
    device_name = next((name for name, eid in DEVICE_NAME_MAPPING.items() if eid == entity_id), pool)
    await update_prediction_for_device(entity_id, device_name)
    
    return {
        "message": f"Prediction cache refreshed for {device_name}",
        "entity_id": entity_id
    }


@app.get("/admin/devices")
def list_devices():
    """List all available devices and their mappings"""
    return {
        "total_devices": len(DEVICE_NAME_MAPPING),
        "devices": {name: eid for name, eid in DEVICE_NAME_MAPPING.items()},
        "pool_mappings": {f"pool_{num}": eid for num, eid in DEVICE_POOL_MAPPING.items()},
        "mapped_pools": len(DEVICE_POOL_MAPPING)
    }


@app.post("/admin/refresh-devices")
def refresh_device_mappings():
    """Refresh device mappings from ThingsBoard"""
    global DEVICE_NAME_MAPPING, DEVICE_POOL_MAPPING
    try:
        DEVICE_NAME_MAPPING, DEVICE_POOL_MAPPING = initialize_device_mapping()
        return {
            "message": "Device mappings refreshed",
            "total_devices": len(DEVICE_NAME_MAPPING),
            "mapped_pools": len(DEVICE_POOL_MAPPING)
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to refresh devices: {str(e)}")


@app.get("/admin/resolve/{identifier}")
def resolve_identifier(identifier: str):
    """Resolve an identifier to an entity ID"""
    entity_id = get_entity_id(identifier)
    if not entity_id:
        raise HTTPException(
            status_code=404,
            detail=f"Cannot resolve identifier '{identifier}'. Available: {list(DEVICE_NAME_MAPPING.keys())}"
        )
    
    device_name = next((name for name, eid in DEVICE_NAME_MAPPING.items() if eid == entity_id), identifier)
    return {
        "identifier": identifier,
        "entity_id": entity_id,
        "device_name": device_name
    }


# ==================== Dashboard Route ====================

@app.get("/dashboard/vstring/{pool}", response_class=HTMLResponse)
def dashboard_pool(request: Request, pool: str):
    """
    Dashboard page for a specific pool or device.
    Supports both pool numbers and direct device names.
    """
    try:
        # Try to resolve as pool number first
        entity_id = get_entity_id(pool)
        if not entity_id:
            raise HTTPException(
                status_code=404,
                detail=f"Device not found: '{pool}'. Available: {list(DEVICE_NAME_MAPPING.keys())}"
            )
        
        # If it's a pool number, extract it
        try:
            pool_int = validate_pool_number(extract_pool_number(pool))
            display_name = f"Pool {pool_int}"
        except:
            # It's a device name
            display_name = pool
            
    except HTTPException as e:
        raise HTTPException(status_code=404, detail=f"Invalid identifier: {e.detail}")

    groups = metric_groups()
    root_path = request.scope.get("root_path", "")

    context = {
        "request": request,
        "title": f"Hệ thống quản lý chất lượng nước",
        "pools": [],
        "default_pool": pool,
        "default_window": 10,
        "smoothing_default": False,
        "ws_base": root_path,
        "theme": {
            "fg": "#1f2937",
            "bg": "#ffffff",
            "card": "#f9fafb",
            "accent": "#0ea5e9",
            "muted": "#6b7280"
        },
        "metrics": METRICS,
        "y_axis_groups": groups,
        "fixed_pool": True,
        "predict_base": f"{root_path}/predict/vstring",
    }
    return templates.TemplateResponse("dashboard.html", context)


# ==================== Run Server ====================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8036, log_level="info")