# train_xgboost.py
import pandas as pd
import numpy as np
import os
import joblib
from sklearn.preprocessing import RobustScaler
from xgboost import XGBRegressor
from typing import List

# --- Configuration (Must match the forecast_module) ---
CONFIGS = {
    "MAX_LAG": 64,
    "PRED_LEN": 16, 
    "C_OUT": 5,
    "INPUT_COLUMNS": ['DO','pH','salinity','temperature','turbidity'],
    "ASSETS_DIR": ".XGBoost/production_assets",
    "DATA_FILE": "/home/ser/AquaLab25/ARIMA stuff/Experimental data/Pretreated data.csv" # The file to load
}

# --- 1. Data Loading ---

def load_training_data(file_path: str, required_cols: List[str]) -> pd.DataFrame:
    """Loads the CSV file and performs initial validation."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Training data file not found at: {file_path}")
        
    df = pd.read_csv(file_path)
    
    # Ensure required columns are present
    missing_cols = [col for col in required_cols if col not in df.columns]
    if missing_cols:
        raise ValueError(f"CSV is missing required columns: {missing_cols}")

    # Use only the required columns and handle any potential NaNs (e.g., simple imputation or drop)
    df = df[required_cols].dropna() 
    
    if len(df) < CONFIGS["MAX_LAG"] + 1:
        raise ValueError(
            f"Dataset is too short ({len(df)} rows). Need at least {CONFIGS['MAX_LAG'] + 1} rows "
            f"to create a single feature-target pair."
        )

    print(f"Data loaded successfully. Shape: {df.shape}")
    return df

# --- 2. Feature Engineering ---

def create_dataset_for_xgboost(df: pd.DataFrame, max_lag: int) -> tuple:
    """
    Transforms the time series data into a supervised learning format:
    X (features) = lagged values of all columns
    y (target) = next timestep's values for all columns
    """
    data = df.values
    N, C = data.shape
    X, Y = [], []
    
    # Iterate through the data to create windows
    for i in range(N - max_lag):
        # Features (X): values from t-MAX_LAG to t-1
        # Flattened array of size (MAX_LAG * C)
        feature_window = data[i:i + max_lag, :].flatten()
        X.append(feature_window)
        
        # Target (Y): value at t (the next step)
        target_step = data[i + max_lag, :]
        Y.append(target_step)
        
    return np.array(X), np.array(Y)

# --- 3. Main Training & Export Function ---

def train_and_export_xgboost():
    """Executes the full training workflow and exports the necessary assets."""
    
    # --- Setup ---
    print("Starting XGBoost training and export script...")
    os.makedirs(CONFIGS["ASSETS_DIR"], exist_ok=True)
    
    # 1. Load Data
    data_path = CONFIGS["DATA_FILE"]
    try:
        df = load_training_data(data_path, CONFIGS["INPUT_COLUMNS"])
    except Exception as e:
        print(f"❌ ERROR loading data: {e}")
        return

    # 2. Scaling (Fit on the raw data)
    # The scaler must be fitted on the UN-SCALED training data before feature engineering.
    scaler = RobustScaler()
    scaled_data = scaler.fit_transform(df.values)
    
    # Create a scaled DataFrame for feature engineering
    df_scaled = pd.DataFrame(scaled_data, columns=CONFIGS["INPUT_COLUMNS"])
    
    # 3. Feature Engineering
    X, Y = create_dataset_for_xgboost(df_scaled, CONFIGS["MAX_LAG"])
    
    # Split data (using the first 80% of the feature/target pairs for training)
    split = int(0.8 * len(X))
    X_train, X_test = X[:split], X[split:]
    Y_train, Y_test = Y[:split], Y[split:]
    
    print(f"Dataset shapes: X_train={X_train.shape}, Y_train={Y_train.shape}")

    # 4. Model Training
    # Use 'multi:reg:squarederror' for multi-output regression
    model = XGBRegressor(
        n_estimators=100,
        objective='reg:squarederror',
        n_jobs=-1,
        random_state=42
    )
    
    print("Training XGBoost Regressor...")
    model.fit(X_train, Y_train)
    print("Training complete.")
    
    # Optional: Evaluate
    score = model.score(X_test, Y_test)
    print(f"Model R-squared on test set: {score:.4f}")

    # 5. Export Assets
    
    # Save Scaler
    scaler_path = os.path.join(CONFIGS["ASSETS_DIR"], 'scaler.pkl')
    joblib.dump(scaler, scaler_path)
    print(f"✅ Saved scaler to: {scaler_path}")
    
    # Save Model
    model_path = os.path.join(CONFIGS["ASSETS_DIR"], 'xgboost_farm.pkl')
    joblib.dump(model, model_path)
    print(f"✅ Saved XGBoost model to: {model_path}")
    
    print("\nAssets successfully exported for use with the forecasting module.")

if __name__ == '__main__':
    train_and_export_xgboost()
