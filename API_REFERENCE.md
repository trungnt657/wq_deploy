# Water Quality Prediction Service - API Reference

## Overview

Complete API documentation for the Water Quality Prediction Service. All endpoints are prefixed with `/trung`.

**Base URL:** `http://localhost:1903/trung`

---

## Table of Contents

- [Status Endpoints](#status-endpoints)
- [Data Endpoints](#data-endpoints)
- [Prediction Endpoints](#prediction-endpoints)
- [WebSocket Endpoints](#websocket-endpoints)
- [Dashboard Endpoints](#dashboard-endpoints)
- [Admin Endpoints](#admin-endpoints)
- [Error Responses](#error-responses)
- [Examples](#examples)

---

## Status Endpoints

### Health Check
```
GET /health
```

Check if service is running and operational.

**Response:** `200 OK`
```json
{
  "status": "healthy",
  "timestamp": "2025-12-09T10:30:00.123456",
  "active_connections": {
    "pool_1": 0,
    "device_name": 1
  },
  "metrics_count": 5,
  "total_devices": 3,
  "mapped_pools": 2,
  "version": "2.0.0"
}
```

**Status Codes:**
- `200` - Service is healthy
- `500` - Service failed to initialize

---

### Root Endpoint
```
GET /
```

Get API information and available endpoints.

**Response:** `200 OK`
```json
{
  "message": "Water Quality Prediction API",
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
  "total_devices": 3,
  "mapped_pools": [1, 2],
  "available_metrics": ["pH", "temperature", "salinity", "DO", "turbidity"]
}
```

---

## Data Endpoints

### Get Time-Series Data
```
GET /get/vstring/{identifier}
```

Fetch historical water quality measurements from ThingsBoard.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `identifier` | string | Yes | Pool number (1-10) or device name |

**Response:** `200 OK` - Array of records
```json
[
  {
    "date": "2025-12-09T09:00:00+07:00",
    "pH": 7.2,
    "temperature": 28.5,
    "salinity": 32.1,
    "DO": 7.8,
    "turbidity": 2.3
  },
  {
    "date": "2025-12-09T10:00:00+07:00",
    "pH": 7.25,
    "temperature": 28.8,
    "salinity": 32.0,
    "DO": 7.6,
    "turbidity": 2.2
  }
]
```

**Status Codes:**
- `200` - Data retrieved successfully
- `404` - Device not found
- `500` - Data fetch error

**Example:**
```bash
# By pool number
curl http://localhost:1903/trung/get/vstring/1

# By device name
curl http://localhost:1903/trung/get/vstring/Pool_1_Sensor
```

---

## Prediction Endpoints

### Get Predictions
```
GET /predict/vstring/{identifier}?force_refresh=false
```

Get predicted water quality metrics for the next 24 hours.

**Parameters:**
| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| `identifier` | string | Yes | - | Pool number or device name |
| `force_refresh` | boolean | No | false | Bypass cache, generate new prediction |

**Response:** `200 OK` - Array of predictions
```json
[
  {
    "date": "2025-12-09T11:00:00+07:00",
    "pH": 7.15,
    "temperature": 28.8,
    "salinity": 32.2,
    "DO": 7.5,
    "turbidity": 2.4
  },
  {
    "date": "2025-12-09T12:00:00+07:00",
    "pH": 7.18,
    "temperature": 29.1,
    "salinity": 32.3,
    "DO": 7.4,
    "turbidity": 2.5
  }
]
```

**Response Metadata (with mode):**
```json
{
  "entity_id": "device-id-123",
  "mode": "cached",  // "cached", "real", "demo", "demo_fallback"
  "data": [...]
}
```

**Status Codes:**
- `200` - Prediction retrieved successfully
- `404` - Device not found
- `500` - Prediction generation error

**Caching Info:**
- First request: 2-3 seconds (generates prediction)
- Subsequent requests: <100ms (from cache)
- Cache expiration: 5 minutes (configurable)

**Example:**
```bash
# Get cached prediction
curl http://localhost:1903/trung/predict/vstring/1

# Force fresh prediction
curl "http://localhost:1903/trung/predict/vstring/1?force_refresh=true"

# By device name
curl http://localhost:1903/trung/predict/vstring/Pool_1_Sensor
```

---

## WebSocket Endpoints

### Real-Time Data Stream
```
WS /ws/{identifier}?keys=pH,temperature
```

Establish WebSocket connection for real-time data streaming.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `identifier` | string | Yes | Pool number or device name |
| `keys` | string | No | Comma-separated metric keys (pH, temperature, salinity, DO, turbidity) |

**Message Types:**

#### History Message (on connect)
```json
{
  "type": "history",
  "data": [
    {
      "date": "2025-12-09T09:00:00+07:00",
      "pH": 7.2,
      "temperature": 28.5
    },
    ...
  ]
}
```

#### Point Message (new data)
```json
{
  "type": "point",
  "data": {
    "date": "2025-12-09T10:00:00+07:00",
    "pH": 7.25,
    "temperature": 28.8
  }
}
```

#### Status Message
```json
{
  "type": "status",
  "message": "Streaming started for pool_1"
}
```

#### Error Message
```json
{
  "type": "error",
  "message": "No device found for 'invalid_pool'"
}
```

**WebSocket Close Codes:**
- `1000` - Normal closure
- `1008` - Policy violation (invalid parameters)
- `1011` - Server error

**JavaScript Example:**
```javascript
const ws = new WebSocket('ws://localhost:1903/trung/ws/1?keys=pH,temperature');

ws.onopen = () => {
  console.log('Connected');
};

ws.onmessage = (event) => {
  const msg = JSON.parse(event.data);
  
  switch(msg.type) {
    case 'history':
      console.log('Historical data:', msg.data);
      break;
    case 'point':
      console.log('New point:', msg.data);
      break;
    case 'status':
      console.log('Status:', msg.message);
      break;
    case 'error':
      console.error('Error:', msg.message);
      break;
  }
};

ws.onerror = (error) => {
  console.error('WebSocket error:', error);
};

ws.onclose = () => {
  console.log('Connection closed');
};
```

**Python Example:**
```python
import asyncio
import websockets
import json

async def stream_data():
    uri = "ws://localhost:1903/trung/ws/1?keys=pH,temperature"
    async with websockets.connect(uri) as websocket:
        while True:
            msg = await websocket.recv()
            data = json.loads(msg)
            print(f"{data['type']}: {data}")

asyncio.run(stream_data())
```

---

## Dashboard Endpoints

### Dashboard Page
```
GET /dashboard/vstring/{identifier}
```

Get interactive HTML dashboard with graphs and real-time updates.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `identifier` | string | Yes | Pool number or device name |

**Response:** `200 OK` - HTML page

**Status Codes:**
- `200` - Dashboard loaded
- `404` - Device not found

**Features:**
- Real-time charts (last 10 measurements)
- Prediction graphs (next 24 hours)
- Metric smoothing option
- Time window selector
- WebSocket auto-connection

**Example:**
```
http://localhost:1903/trung/dashboard/vstring/1
http://localhost:1903/trung/dashboard/vstring/Pool_1_Sensor
```

---

## Admin Endpoints

### Get Cache Status
```
GET /admin/cache/status
```

View current prediction cache state and expiration times.

**Response:** `200 OK`
```json
{
  "total_cached": 2,
  "cache_ttl": 300,
  "update_interval": 60,
  "background_task_running": true,
  "entries": [
    {
      "device": "Pool 1",
      "entity_id": "device-id-123",
      "age_seconds": 45,
      "expires_in": 255,
      "is_expired": false
    },
    {
      "device": "Pool 2",
      "entity_id": "device-id-456",
      "age_seconds": 120,
      "expires_in": 180,
      "is_expired": false
    }
  ]
}
```

---

### Clear Cache
```
POST /admin/cache/clear
```

Clear all predictions from cache or specific device.

**Parameters (Query):**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `entity_id` | string | No | Specific device ID (if omitted, clears all) |

**Response:** `200 OK`
```json
{
  "message": "Cleared all prediction cache"
}
```

**Examples:**
```bash
# Clear all
curl -X POST http://localhost:1903/trung/admin/cache/clear

# Clear specific device
curl -X POST "http://localhost:1903/trung/admin/cache/clear?entity_id=device-id-123"
```

---

### Refresh Cache
```
POST /admin/cache/refresh/{identifier}
```

Manually regenerate prediction for a device.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `identifier` | string | Yes | Pool number or device name |

**Response:** `200 OK`
```json
{
  "message": "Prediction cache refreshed for Pool 1",
  "entity_id": "device-id-123"
}
```

**Example:**
```bash
curl -X POST http://localhost:1903/trung/admin/cache/refresh/1
```

---

### List Devices
```
GET /admin/devices
```

Show all available devices and pool mappings.

**Response:** `200 OK`
```json
{
  "total_devices": 3,
  "devices": {
    "Pool_1_Sensor": "device-id-123",
    "Pool_2_Sensor": "device-id-456",
    "Backup_Sensor": "device-id-789"
  },
  "pool_mappings": {
    "pool_1": "device-id-123",
    "pool_2": "device-id-456"
  },
  "mapped_pools": 2
}
```

---

### Refresh Devices
```
POST /admin/refresh-devices
```

Rediscover all devices from ThingsBoard.

**Response:** `200 OK`
```json
{
  "message": "Device mappings refreshed",
  "total_devices": 5,
  "mapped_pools": 3
}
```

**Status Codes:**
- `200` - Refresh successful
- `500` - Failed to connect to ThingsBoard

---

### Resolve Identifier
```
GET /admin/resolve/{identifier}
```

Test and resolve an identifier to its entity ID.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `identifier` | string | Yes | Pool number or device name |

**Response:** `200 OK`
```json
{
  "identifier": "1",
  "entity_id": "device-id-123",
  "device_name": "Pool_1_Sensor"
}
```

**Status Codes:**
- `200` - Successfully resolved
- `404` - Identifier not found

**Example:**
```bash
curl http://localhost:1903/trung/admin/resolve/1
curl http://localhost:1903/trung/admin/resolve/Pool_1_Sensor
```

---

## Error Responses

### Standard Error Format
```json
{
  "detail": "Error message describing what went wrong"
}
```

### Common HTTP Status Codes

| Code | Meaning | Cause |
|------|---------|-------|
| 200 | OK | Request succeeded |
| 400 | Bad Request | Invalid parameters |
| 404 | Not Found | Device/resource doesn't exist |
| 500 | Internal Server Error | Service error, check logs |

### Example Error Responses

**Device Not Found (404):**
```json
{
  "detail": "No device found for identifier 'invalid'. Available devices: ['Pool_1_Sensor', 'Pool_2_Sensor']"
}
```

**Login Failed (500):**
```json
{
  "detail": "Internal server error"
}
```

---

## Examples

### Bash/cURL

#### Get health status
```bash
curl -s http://localhost:1903/trung/health | jq .
```

#### Fetch time-series data
```bash
curl -s http://localhost:1903/trung/get/vstring/1 | jq .
```

#### Get predictions with caching
```bash
# First request (generates)
time curl -s http://localhost:1903/trung/predict/vstring/1 > /dev/null

# Second request (cached - much faster)
time curl -s http://localhost:1903/trung/predict/vstring/1 > /dev/null

# Force refresh (regenerate)
curl -s "http://localhost:1903/trung/predict/vstring/1?force_refresh=true" | jq .
```

#### Check cache status
```bash
curl -s http://localhost:1903/trung/admin/cache/status | jq '.entries[] | {device, age_seconds, expires_in}'
```

#### Clear cache
```bash
curl -X POST http://localhost:1903/trung/admin/cache/clear
```

#### List devices
```bash
curl -s http://localhost:1903/trung/admin/devices | jq .
```

### Python

#### Fetch predictions
```python
import requests
import json

url = "http://localhost:1903/trung/predict/vstring/1"
response = requests.get(url)

if response.status_code == 200:
    predictions = response.json()
    for pred in predictions[:3]:  # First 3
        print(f"{pred['date']}: pH={pred['pH']}, Temp={pred['temperature']}")
else:
    print(f"Error: {response.status_code}")
```

#### Monitor cache
```python
import requests
import time

while True:
    cache = requests.get("http://localhost:1903/trung/admin/cache/status").json()
    print(f"Cached: {cache['total_cached']} devices")
    for entry in cache['entries']:
        print(f"  {entry['device']}: expires in {entry['expires_in']}s")
    time.sleep(30)
```

### JavaScript/Node.js

#### WebSocket streaming
```javascript
const ws = new WebSocket('ws://localhost:1903/trung/ws/1?keys=pH,temperature');

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  if (data.type === 'point') {
    console.log(`pH: ${data.data.pH}, Temp: ${data.data.temperature}°C`);
  }
};
```

#### Fetch API
```javascript
async function getPredictions() {
  const response = await fetch('http://localhost:1903/trung/predict/vstring/1');
  const predictions = await response.json();
  console.log(predictions);
}

getPredictions();
```

---

## Rate Limiting

Currently no built-in rate limiting. Implement at reverse proxy level (Nginx, CloudFlare) if needed.

---

## CORS

CORS is not enabled by default. To enable, add to `new_local.py`:

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Or specific domains
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

---

## Authentication

No authentication required for current version. Implement JWT/API keys at reverse proxy if needed.

---

## Versioning

API version: **2.0.0**

Changes are backward compatible within major version.

---

## Support

For API issues:
1. Check `/health` endpoint
2. Review logs: `docker logs -f wq-service-container`
3. Test with curl before coding
4. Verify device exists: `GET /admin/devices`

---

**Last Updated:** December 9, 2025
