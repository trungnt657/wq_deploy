import logging
import os
import time
from typing import Optional

import requests
from tb_rest_client.rest import ApiException
from tb_rest_client.rest_client_ce import RestClientCE

logging.basicConfig(level=logging.DEBUG,
                    format='%(asctime)s - %(levelname)s - %(module)s - %(lineno)d - %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')

def _resolve_tb_base_url() -> str:
    """Resolve ThingsBoard base URL.

    Priority:
    1) TB_BASE_URL env var if set (must include scheme)
    2) Auto-detect from TB_HOST/TB_PORT (or defaults) by probing /api/auth/login

    This avoids SSL errors like WRONG_VERSION_NUMBER when the port serves plain HTTP.
    """
    explicit = os.getenv("TB_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    host = os.getenv("TB_HOST", "smartaqua.icclab.site").strip()
    port = os.getenv("TB_PORT", "8080").strip()

    candidates = [
        f"https://{host}:{port}",
        f"http://{host}:{port}",
        f"https://{host}",
        f"http://{host}",
    ]

    for base in candidates:
        try:
            r = requests.post(
                f"{base.rstrip('/')}/api/auth/login",
                json={"username": "probe", "password": "probe"},
                timeout=3,
                verify=False,
            )
            # Any HTTP response means the scheme/port is correct (creds may be wrong).
            if r.status_code in (200, 400, 401, 403):
                return base.rstrip("/")
        except requests.exceptions.SSLError:
            continue
        except requests.RequestException:
            continue

    # Fall back to the most common ThingsBoard default if probing failed.
    return f"http://{host}:{port}".rstrip("/")


# ThingsBoard REST API URL (configurable via env)
url = _resolve_tb_base_url()

# Default Tenant Administrator credentials (override via env)
username = os.getenv("TB_USERNAME", "hoang.pm@vinuni.edu.vn")
password = os.getenv("TB_PASSWORD", "123456")

def tb_tenant_login():
    """Login to ThingsBoard and return REST client"""
    try:
        logging.info(f"ThingsBoard base_url resolved to: {url}")
        rest_client = RestClientCE(base_url=url)
        rest_client.login(username=username, password=password)
        logging.info("Successfully logged in to ThingsBoard")
        return rest_client
    except ApiException as e:
        logging.error(f"API Exception during login: {e}")
        return None
    except Exception as e:
        logging.error(f"Error during login: {e}")
        return None

def tb_get_timeseries_keys(client: RestClientCE, entity_type: str, entity_id: str):
    # directly call the controller with explicit type
    return client.telemetry_controller.get_timeseries_keys_using_get1(
        entity_type=entity_type,
        entity_id=entity_id
    )

def tb_get_deviceids_by_name(client: RestClientCE, device_name: str):
    # search for devices with the given name
    page_data = client.device_controller.get_devices_using_get(
        page_size=10,
        page=0,
        text_search=device_name
    )
    device_ids = []
    for device in page_data.data:
        if device.name == device_name:
            device_ids.append(device.id.id)
    return device_ids

def tb_get_timeseries(client: RestClientCE,
                      entity_type: str,
                      entity_id: str,
                      keys: Optional[list] = None,
                      start_ts: Optional[int] = None,
                      end_ts: Optional[int] = None):
    # 1) get keys if not provided
    if keys is None:
        keys = tb_get_timeseries_keys(client, entity_type, entity_id)
        print(keys)
    # 2) default to last hour
    if start_ts is None or end_ts is None:
        now = int(time.time() * 1000)
        start_ts, end_ts = now - 3600000, now
    # 3) fetch the actual timeseries
    keys_str = ",".join(str(k) for k in keys) if keys else ""
    return client.telemetry_controller.get_timeseries_using_get(
        entity_type=entity_type,
        entity_id=entity_id,
        keys=keys_str,
        start_ts=start_ts,
        end_ts=end_ts,
        agg="AVG"
    )

def tb_logout(client: RestClientCE):
    try:
        if client:
            client.logout()
            logging.debug("Logged out from ThingsBoard")
    except Exception as e:
        logging.warning(f"Error during logout: {e}")


def tb_get_all_devices(client: RestClientCE = None) -> dict:
    """
    Fetch all devices from ThingsBoard and create a name-to-ID mapping.
    
    Args:
        client: ThingsBoard REST client (if None, will login)
    
    Returns:
        Dictionary mapping device names to device IDs
    """
    should_logout = False
    
    try:
        if client is None:
            client = tb_tenant_login()
            should_logout = True
            
        if client is None:
            logging.error("Cannot connect to ThingsBoard")
            return {}
        
        devices_dict = {}
        page = 0
        page_size = 1000  # Increase page size to get all devices
        
        logging.info("Fetching all devices from ThingsBoard...")
        
        while True:
            try:
                # Use the correct method to fetch tenant devices
                devices_page = client.get_tenant_device_infos(
                    page_size=page_size,
                    page=page,
                    sort_property="name",
                    sort_order="ASC"
                )
                
                logging.debug(f"Fetching page {page}, page_size={page_size}")
                
                if not devices_page:
                    logging.warning(f"No response for page {page}")
                    break
                
                # Check if we have data
                if hasattr(devices_page, 'data') and devices_page.data:
                    logging.info(f"Page {page}: Found {len(devices_page.data)} devices")
                    
                    # Process each device in the page
                    for device in devices_page.data:
                        try:
                            device_id = str(device.id.id)
                            device_name = str(device.name)
                            devices_dict[device_name] = device_id
                            logging.debug(f"  ✓ Device: {device_name} -> {device_id}")
                        except AttributeError as e:
                            logging.warning(f"  ✗ Error extracting device attributes: {e}")
                            logging.debug(f"    Device object: {device}")
                            continue
                        except Exception as e:
                            logging.warning(f"  ✗ Error processing device: {e}")
                            continue
                    
                    # Check if there are more pages
                    if hasattr(devices_page, 'has_next') and devices_page.has_next:
                        logging.debug(f"More pages available, continuing...")
                        page += 1
                    else:
                        logging.info(f"No more pages after page {page}")
                        break
                else:
                    logging.warning(f"No data in page {page}")
                    break
                
            except ApiException as api_err:
                logging.error(f"ThingsBoard API error on page {page}: {api_err}")
                logging.debug(f"API Exception details: {api_err.body if hasattr(api_err, 'body') else 'No body'}")
                break
            except AttributeError as attr_err:
                logging.error(f"Attribute error fetching devices: {attr_err}")
                logging.debug(f"Client object: {client}")
                logging.debug(f"Device controller: {client.device_controller if hasattr(client, 'device_controller') else 'Not found'}")
                break
            except Exception as e:
                logging.error(f"Unexpected error on page {page}: {type(e).__name__}: {e}")
                import traceback
                logging.debug(f"Traceback: {traceback.format_exc()}")
                break
        
        if devices_dict:
            logging.info(f"✅ Successfully fetched {len(devices_dict)} total devices")
            logging.info(f"   Device names: {list(devices_dict.keys())[:10]}{'...' if len(devices_dict) > 10 else ''}")
        else:
            logging.warning("⚠️  No devices found in ThingsBoard")
            logging.info("   Possible reasons:")
            logging.info("   1. No devices added to tenant")
            logging.info("   2. User doesn't have permission to view devices")
            logging.info("   3. API method name changed in newer version")
            
        return devices_dict
        
    except Exception as e:
        logging.error(f"Failed to fetch devices: {type(e).__name__}: {e}")
        import traceback
        logging.debug(f"Full traceback: {traceback.format_exc()}")
        return {}
    finally:
        if should_logout and client:
            try:
                tb_logout(client)
            except Exception as e:
                logging.warning(f"Error during logout: {e}")


# Test function to verify device fetching
def test_device_fetch():
    """Test function to verify device fetching works"""
    logging.info("=== Testing Device Fetch ===")
    
    client = tb_tenant_login()
    if not client:
        logging.error("Login failed!")
        return
    
    try:
        # Try to get devices
        devices = tb_get_all_devices(client)
        
        if devices:
            logging.info(f"✅ Test successful! Found {len(devices)} devices:")
            for name, dev_id in list(devices.items())[:5]:
                logging.info(f"   - {name}: {dev_id}")
        else:
            logging.warning("⚠️  Test found 0 devices")
            
            # Try alternative methods
            logging.info("Trying alternative API methods...")
            
            try:
                # Method 1: Direct API call without pagination
                all_devices = client.device_controller.get_tenant_devices_using_get(
                    page_size=1000,
                    page=0
                )
                logging.info(f"Alternative method result: {all_devices}")
            except Exception as e:
                logging.error(f"Alternative method failed: {e}")
                
    finally:
        tb_logout(client)
        logging.info("=== Test Complete ===")


if __name__ == "__main__":
    # Run test when script is executed directly
    test_device_fetch()