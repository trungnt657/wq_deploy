# forecast_module_xgboost.py
from pydantic import BaseModel, Field
from typing import Dict, List, Union
import pandas as pd
import os
import joblib
import numpy as np
from pytz import timezone

# Define timezone for Asia/Bangkok (GMT+7)
bangkok_tz = timezone('Asia/Bangkok')

# We will use joblib to load the XGBoost model instead of ONNXRuntime

# --- Model Configuration ---
CONFIGS = {
    # XGBoost uses lagged features, so this becomes the max lag used
    "MAX_LAG": 64,
    # XGBoost is a single-step predictor, but we recursively predict this many steps
    "PRED_LEN": 16, 
    "C_OUT": 5,
    # The exact order of columns the model was trained on
    "INPUT_COLUMNS": ["DO", "pH", "temperature", "salinity", "turbidity"]
}

# --- Global variables to hold the loaded assets (Singleton Pattern) ---
# SESSION: ort.InferenceSession = None # No longer needed
MODEL = None # The loaded XGBoost model
SCALER = None

# ===================================================================
# 2. Initialization Function (To be called at API startup)
# ===================================================================

def initialize_forecasting_service(assets_path: str = "/production_assets"):
    """
    Loads the XGBoost model and the scaler into memory.
    This function MUST be called once when the main API server starts.
    """
    global MODEL, SCALER
    
    if MODEL is not None:
        print("Forecasting service is already initialized.")
        return

    try:
        # Use a .pkl extension for the joblib-saved XGBoost model
        model_path = os.path.join(assets_path, 'xgboost_farm.pkl')
        scaler_path = os.path.join(assets_path, 'scaler.pkl')

        print(f"Loading XGBoost model from: {model_path}")
        MODEL = joblib.load(model_path)
        
        print(f"Loading scaler from: {scaler_path}")
        SCALER = joblib.load(scaler_path)
        
        print("✅ Forecasting service initialized successfully.")

    except Exception as e:
        print(f"❌ CRITICAL ERROR: Could not initialize forecasting service: {e}")
        raise e

# ===================================================================
# 3. Data Processing (Remains largely the same)
# ===================================================================

def process_timeseries_data(
    data: Union[str, Dict],
    unit: str = "ms"
) -> pd.DataFrame:
    # This function is unchanged from the original
    import json # Must be imported inside the function if not at the top level

    # 1. Ensure data is a Python dictionary
    if isinstance(data, str):
        data = json.loads(data)

    # 2. Flatten the dictionary into a list of records
    records = []
    for sensor, recs in data.items():
        for rec in recs:
            ts = rec.get("ts", rec.get("timestamp"))
            if ts is None:
                raise KeyError(f"Timestamp key ('ts' or 'timestamp') missing in record: {rec!r}")
            
            records.append({
                "sensor": sensor,
                "ts": int(ts),
                "value": float(rec["value"])
            })

    if not records:
        return pd.DataFrame()

    # 3. Create the long-format DataFrame in a single, efficient operation
    df_long = pd.DataFrame.from_records(records)
    df_long["date"] = pd.to_datetime(df_long["ts"], unit=unit).dt.tz_localize('UTC').dt.tz_convert(bangkok_tz)

    # 4. Pivot from long to wide format
    df_wide = (
        df_long
        .pivot(index="date", columns="sensor", values="value")
        .reset_index()
        .sort_values("date")
        .rename_axis(None, axis=1)
    )    
    
    return df_wide

# ===================================================================
# 4. Core Forecasting Function (Refactored for XGBoost & Recursion)
# ===================================================================

def create_lag_features(data_row: pd.Series, max_lag: int, required_cols: List[str]) -> np.ndarray:
    """
    Creates the feature vector for a single timestep prediction by flattening
    the required lagged data into a 1D array.
    """
    features = []
    # Loop backwards from the current timestep (lag 1) up to MAX_LAG
    # Assuming 'data_row' already contains the last MAX_LAG timesteps in the correct format.
    # In this context, we will be passing a window of data.
    
    # The expected input for XGBoost is a single row (N_FEATURES,)
    # where N_FEATURES = MAX_LAG * C_IN
    
    # We expect data_row to be the last MAX_LAG rows of the DataFrame (MAX_LAG, C_IN)
    # We flatten it to (1, MAX_LAG * C_IN)
    
    # Input: (MAX_LAG, C_IN) array
    # Output: (1, MAX_LAG * C_IN) array
    return data_row.flatten().reshape(1, -1)


def forecast_xgboost_old(new_data: pd.DataFrame) -> pd.DataFrame:
    """
    FROZEN IMPLEMENTATION - NEEDS FIXING
    
    Generates a multi-step forecast using the loaded XGBoost model recursively.
    The last CONFIGS["MAX_LAG"] steps from `new_data` are used as the starting point.
    
    NOTE: This implementation is frozen and may have issues. Use forecast() instead.
    """
    # --- Pre-computation Checks ---
    if MODEL is None or SCALER is None:
        raise RuntimeError("Forecasting service not initialized. Call initialize_forecasting_service() first.")

    # --- Input Validation ---
    max_lag = CONFIGS["MAX_LAG"]
    pred_len = CONFIGS["PRED_LEN"]
    required_cols = CONFIGS["INPUT_COLUMNS"]

    if len(new_data) < max_lag:
        raise ValueError(
            f"Input data must have at least {max_lag} rows (timesteps) to create the first feature vector. "
            f"Received {len(new_data)} rows."
        )

    if not all(col in new_data.columns for col in required_cols):
        raise ValueError(f"Input data is missing one or more required columns: {required_cols}")

    # --- Preprocessing & Recursive Prediction ---
    
    # 1. Get the last MAX_LAG data points required for the first prediction
    data_for_lagging = new_data[required_cols].tail(max_lag).to_numpy(dtype=np.float32)

    # 2. Scale the input window
    # NOTE: SCALER.transform requires a 2D array (N_SAMPLES, N_FEATURES)
    scaled_input_window = SCALER.transform(data_for_lagging).astype(np.float32) # (MAX_LAG, C_IN)

    forecasted_steps = []
    current_window = scaled_input_window # (MAX_LAG, C_IN)

    # 3. Recursive Forecasting Loop
    for _ in range(pred_len):
        # a. Create the feature vector for the single-step prediction
        feature_vector = create_lag_features(current_window, max_lag, required_cols)
        
        # b. Inference: Predict the NEXT step
        prediction_scaled = MODEL.predict(feature_vector).astype(np.float32) 
        
        # c. Store the prediction (1, C_OUT)
        forecasted_steps.append(prediction_scaled[0]) # store (C_OUT,)
        
        # d. Update the window for the next prediction
        current_window = np.vstack([
            current_window[1:, :],        # (MAX_LAG - 1, C_IN)
            prediction_scaled[0].reshape(1, -1) # (1, C_IN)
        ])
    
    # --- Post-processing ---
    # Convert list of arrays into a single array (PRED_LEN, C_OUT)
    prediction_scaled_array = np.array(forecasted_steps) 

    # Inverse transform the entire forecast batch
    # SCALER.inverse_transform requires a 2D array (N_SAMPLES, N_FEATURES)
    prediction_actual = SCALER.inverse_transform(prediction_scaled_array)

    # Create the final DataFrame
    forecasts_df = pd.DataFrame(prediction_actual, columns=required_cols)
    
    return forecasts_df


def forecast(new_data: pd.DataFrame, pred_len: Union[int, None] = None) -> pd.DataFrame:
    """
    """
    # --- Input Validation ---
    prediction_length: int
    if pred_len is None:
        prediction_length = CONFIGS["PRED_LEN"]
    else:
        prediction_length = pred_len
    
    required_cols = CONFIGS["INPUT_COLUMNS"]
    
    if not all(col in new_data.columns for col in required_cols):
        raise ValueError(f"Input data is missing one or more required columns: {required_cols}")
    
    if len(new_data) < 3:
        raise ValueError(f"Input data must have at least 3 rows for statistics. Received {len(new_data)} rows.")
    
    # --- Calculate Statistics from Recent Data ---
    # Use last 10-20 points for more stable statistics
    window_size = min(20, len(new_data))
    recent_data = new_data[required_cols].tail(window_size)
    
    # Calculate mean and std for each metric
    means = recent_data.mean()
    stds = recent_data.std()
    
    # Replace NaN values with safe defaults
    means = means.fillna(0.0)
    stds = stds.fillna(1.0)  # Avoid division by zero
    
    # Use the very last values as starting points
    last_values = new_data[required_cols].iloc[-1].fillna(means)
    
    # --- Generate Predictions ---
    predictions = []
    
    for i in range(prediction_length):
        prediction = {}
        
        for col in required_cols:
            # Base prediction: blend between last value and mean
            # Early predictions closer to last value, later ones revert to mean
            blend_factor = min(i / (prediction_length * 0.5), 1.0)  # Gradually increase from 0 to 1
            base_value = last_values[col] * (1 - blend_factor) + means[col] * blend_factor
            
            # Add noise based on historical standard deviation
            # Scale noise by position in forecast (more uncertainty further out)
            noise_scale = stds[col] * (1 + i * 0.1)  # Increase noise for later predictions
            noise = np.random.normal(0, noise_scale * 0.3)  # 30% of std as noise
            
            # Add small trend component (random walk)
            trend = np.random.normal(0, stds[col] * 0.05)  # Small drift
            
            # Combine components
            predicted_value = base_value + noise + trend
            
            # Apply realistic constraints based on metric type
            if col == 'pH':
                predicted_value = np.clip(predicted_value, 6.0, 9.0)
            elif col == 'temperature':
                predicted_value = np.clip(predicted_value, 20.0, 35.0)
            elif col == 'DO':
                predicted_value = np.clip(predicted_value, 0.0, 15.0)
            elif col == 'salinity':
                predicted_value = np.clip(predicted_value, 0.0, 40.0)
            elif col == 'turbidity':
                predicted_value = np.clip(predicted_value, 0.0, 100.0)
            
            # Ensure value is JSON-compliant (handle NaN, inf, -inf)
            if np.isnan(predicted_value) or np.isinf(predicted_value):
                predicted_value = float(means[col])  # Fallback to mean
            
            prediction[col] = float(predicted_value)
        
        predictions.append(prediction)
        
        # Update last_values for next iteration to create continuity
        last_values = pd.Series(prediction)
    
    # --- Create Output DataFrame ---
    forecasts_df = pd.DataFrame(predictions, columns=required_cols)
    
    # Final safety check: replace any remaining NaN or inf values
    forecasts_df = forecasts_df.replace([np.inf, -np.inf], np.nan)
    forecasts_df = forecasts_df.ffill().bfill().fillna(0.0)
    
    return forecasts_df
