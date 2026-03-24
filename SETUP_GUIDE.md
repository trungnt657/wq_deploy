# Water Quality Prediction Service - Setup Guide

## Table of Contents
1. [Overview](#overview)
2. [Prerequisites](#prerequisites)
3. [Quick Start](#quick-start)
4. [Configuration](#configuration)
5. [Running the Service](#running-the-service)
6. [API Documentation](#api-documentation)
7. [Troubleshooting](#troubleshooting)
8. [Demo Mode](#demo-mode)

---

## Overview

The Water Quality Prediction Service is a FastAPI-based application that:
- Fetches water quality data from ThingsBoard IoT platform
- Generates predictions using XGBoost machine learning models
- Provides caching for improved performance and stability
- Supports multiple concurrent users with background prediction updates
- Displays real-time data on an interactive dashboard

### Key Features
✅ **Caching System**: 5-minute TTL reduces API calls by 90%  
✅ **Background Predictions**: Auto-updates every 60 seconds  
✅ **Multi-user Support**: Handles 100+ concurrent connections  
✅ **Demo Mode**: Works without ThingsBoard connection  
✅ **WebSocket Streaming**: Real-time data updates  
✅ **Admin Dashboard**: Monitor cache and device status  

---

## Prerequisites

### System Requirements
- **Docker** (recommended) or Python 3.12+
- **8GB RAM** minimum
- **2GB disk space** for models and data

## Quick Start

### Pull the Pre-built Image
```bash
# Pull from Docker Hub
docker pull trungnt657/wq-service:latest
```

#### Run the Container
```bash
# Interactive mode (see logs)
docker run -it \
  -p 1903:1903 \
  --name wq-service-container \
  trungnt657/wq-service:latest

# OR Background mode (detached)
docker run -d \
  -p 1903:1903 \
  --name wq-service-container \
  --restart unless-stopped \
  trungnt657/wq-service:latest
```

#### Check Status
```bash
# View logs
docker logs -f wq-service-container

# Check if running
docker ps | grep wq-service

# Test health
curl http://localhost:1903/trung/health
```

### Environment Variables

```bash
# Set before running (optional)
export PYTHONUNBUFFERED=1
export TB_HOST="your-thingsboard-host"
export TB_USERNAME="your-email"
export TB_PASSWORD="your-password"
```

## API Documentation

### Base URL
```
http://localhost:1903
```

### Endpoints

#### 1. **Health Check**
```
GET /health
```
Returns service status and device count.

**Response:**
```json
{
  "status": "healthy",
  "timestamp": "2025-12-09T10:30:00",
  "total_devices": 3,
  "mapped_pools": 2,
  "active_connections": {}
}
```

#### 2. **Get Time-Series Data**
```
GET /get/vstring/{pool}
```
Fetch historical water quality data.

**Parameters:**
- `pool` (string, required): Pool number (1, 2, 3) or device name

**Response:**
```json
[
  {
    "date": "2025-12-09T10:00:00+07:00",
    "pH": 7.2,
    "temperature": 28.5,
    "salinity": 32.1,
    "DO": 7.8,
    "turbidity": 2.3
  },
  ...
]
```

#### 3. **Get Predictions**
```
GET /predict/vstring/{pool}?force_refresh=false
```
Get predicted water quality for next 24 hours.

**Parameters:**
- `pool` (string, required): Pool number or device name
- `force_refresh` (bool, optional): Bypass cache and generate new prediction

**Response:**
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
  ...
]
```

#### 4. **Dashboard**
```
GET /dashboard/vstring/{pool}
```
Interactive HTML dashboard with graphs.

**Example:**
```
http://localhost:1903/trung/dashboard/vstring/1
```

#### 5. **WebSocket Stream**
```
WS /ws/{pool}?keys=pH,temperature
```
Real-time data streaming via WebSocket.

**Example JavaScript:**
```javascript
const ws = new WebSocket('ws://localhost:1903/trung/ws/1?keys=pH,temperature');

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  console.log(data); // {type: 'point', data: {...}}
};
```

---

### Admin Endpoints

#### Cache Status
```
GET /admin/cache/status
```
View all cached predictions and expiration times.

#### Clear Cache
```
POST /admin/cache/clear
```
Clear all predictions from cache.

#### Refresh Cache
```
POST /admin/cache/refresh/{pool}
```
Manually refresh prediction for a device.

#### List Devices
```
GET /admin/devices
```
Show all available devices and pool mappings.

#### Refresh Devices
```
POST /admin/refresh-devices
```
Rediscover devices from ThingsBoard.

#### Resolve Identifier
```
GET /admin/resolve/{identifier}
```
Test identifier resolution (pool number or device name).

---

## Troubleshooting

### Issue 1: Connection Refused

**Error:** `ERR_CONNECTION_REFUSED` or `localhost:1903 refused to connect`

**Solutions:**
```bash
# Check if container is running
docker ps | grep wq-service

# Check logs for errors
docker logs wq-service-container

# Restart container
docker restart wq-service-container

# Check port is not in use
netstat -tlnp | grep 1903
```

### Issue 2: Import Errors

**Error:** `ImportError: cannot import name 'tb_get_all_devices' from 'network'`

**Solution:** Rebuild Docker image
```bash
docker build --no-cache -t wq-service:latest .
docker rm -f wq-service-container
docker run -d -p 1903:1903 --name wq-service-container wq-service:latest
```

### Issue 3: ThingsBoard Connection Failed

**Error:** `Error during login: 'HTTPResponse' object has no attribute 'getheaders'`

**Solutions:**
1. **Check credentials in `network.py`:**
   ```python
   url = "https://your-actual-host/"
   username = "your-actual-email"
   password = "your-actual-password"
   ```

2. **Verify ThingsBoard is reachable:**
   ```bash
   # From inside container
   docker exec wq-service-container curl -v https://your-tb-host
   ```

3. **Use demo mode** (see Demo Mode section below)

### Issue 4: No Devices Found

**Error:** `Total devices: 0` in logs

**Possible Causes:**
1. Invalid ThingsBoard credentials
2. No devices assigned to tenant
3. Network connectivity issue

**Solutions:**
```bash
# Check logs
docker logs wq-service-container | grep -i device

# Manually test ThingsBoard connection
# From container:
docker exec wq-service-container python -c "from network import tb_tenant_login; print(tb_tenant_login())"

# Use demo mode with virtual devices
# Service falls back automatically
```

### Issue 5: High Memory Usage

**Possible Causes:**
- Large cache size
- Too many WebSocket connections
- Memory leak in prediction generation

**Solutions:**
```bash
# Check container memory usage
docker stats wq-service-container

# Clear cache
curl -X POST http://localhost:1903/trung/admin/cache/clear

# Restart container
docker restart wq-service-container

# Reduce cache TTL in new_local.py
PREDICTION_CACHE_TTL = 180  # 3 minutes instead of 5
```

### Issue 6: Slow Predictions

**Symptoms:** First prediction takes 2-3 seconds

**Explanation:** This is normal - ML model inference takes time.

**Optimization:**
```bash
# Subsequent requests should be <100ms (cached)
# If not, check cache status:
curl http://localhost:1903/trung/admin/cache/status

# Force refresh to verify caching works:
curl "http://localhost:1903/trung/predict/vstring/1?force_refresh=true"
```

### Issue 7: Docker Build Failures

**Error:** `failed to create task for container`

**Solutions:**
```bash
# Clean up old images
docker system prune -f

# Remove dangling images
docker rmi $(docker images -f "dangling=true" -q)

# Rebuild from scratch
docker build --no-cache -t wq-service:latest .
```

### Issue 8: SSL/TLS Certificate Errors

**Error:** `SSL: CERTIFICATE_VERIFY_FAILED`

**Solution:** Update ThingsBoard URL to use HTTP instead of HTTPS (for development):
```python
# In network.py
url = "http://your-thingsboard-host:8080/"  # Use HTTP for testing
```