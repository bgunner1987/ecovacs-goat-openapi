"""Constants for the Ecovacs GOAT Open API integration."""

from datetime import timedelta

DOMAIN = "ecovacs_goat_openapi"

CONF_API_KEY = "api_key"
CONF_BASE_URL = "base_url"
CONF_NICKNAME = "nickname"
# No longer offered in the UI, but a value stored by an older version is kept.
CONF_SCAN_INTERVAL = "scan_interval"
# Only stored after the mower was renamed: the nickname the entities and the
# device were registered with, so a rename does not create new ones.
CONF_REGISTRY_NAME = "registry_name"

DEFAULT_BASE_URL = "https://open.ecovacs.com"
DEFAULT_SCAN_INTERVAL_SECONDS = 60
MIN_SCAN_INTERVAL_SECONDS = 15

# A short cloud or radio outage keeps the last known state. After this time the
# state can no longer be trusted and the entities become unavailable.
MAX_STATE_AGE = timedelta(minutes=10)

ENDPOINT_ROBOT_CTL = "robot/ctl"
ENDPOINT_ROBOT_DEVICE_LIST = "robot/deviceList"

API_TIMEOUT_SECONDS = 15

ATTR_CLEAN_STATE = "clean_state"
ATTR_CHARGE_STATE = "charge_state"
ATTR_STATION_STATE = "station_state"
ATTR_LAST_RESPONSE = "last_response"
ATTR_NICKNAME = "nickname"
ATTR_ERROR_REASON = "error_reason"
ATTR_ERROR_DETAILS = "error_details"

CLEAN_ACTION_START = "s"
CLEAN_ACTION_RESUME = "r"
CLEAN_ACTION_PAUSE = "p"

# Values of cleanSt and chargeSt in lowercase
MOWING_STATES = {"s", "r", "goposition", "findpet", "cruise", "buildmap"}
PAUSED_STATES = {
    "p",
    "gopositionpause",
    "findpetpause",
    "cruisepause",
    "buildmappause",
}
RETURNING_STATES = {"g", "go", "go-start", "returning"}
RETURNING_PAUSED_STATE = "gp"
DOCKED_STATES = {"sc", "wc", "charging", "charge", "docked"}
