"""Constants for the ANT+ integration."""

DOMAIN = "antplus"
PLATFORMS = ["sensor", "switch", "button", "number", "select"]

ANTPLUS_NETWORK_NUMBER = 0
ANTPLUS_RF_FREQUENCY = 57
DEFAULT_INACTIVITY_TIMEOUT = 30
CONF_FE_CAPABILITY_PROBING = "fe_capability_probing"
DEFAULT_FE_CAPABILITY_PROBING = False
DEVICE_INACTIVITY_TIMEOUT = 60

REMOTE_PACKET_EVENT = "antplus_remote_packet"

REMOTE_GATEWAY_HELLO_EVENT = "antplus_gateway_hello"
REMOTE_ADAPTER_CAPTURE_EVENT = "antplus_adapter_capture"
REMOTE_ADAPTER_CAPTURE_STATE_EVENT = "antplus_adapter_capture_state"
REMOTE_GATEWAY_STATUS_EVENT = "antplus_gateway_status"
REMOTE_CAPTURE_STATE_EVENT = "antplus_capture_state"
REMOTE_ADAPTER_CONTROL_EVENT = "antplus_adapter_control"
REMOTE_ADAPTER_CONTROL_RESULT_EVENT = "antplus_adapter_control_result"
REMOTE_CONTROL_PROTOCOL = 1
REMOTE_CONTROL_TIMEOUT = 20.0
ANTPLUS_EVENT = "antplus_event"

DEVICE_TYPE_SYNC = 1
DEVICE_TYPE_MULTI_SPORT_SPEED_DISTANCE = 15
DEVICE_TYPE_POWER = 11
DEVICE_TYPE_CONTROLS = 16
DEVICE_TYPE_FITNESS_EQUIPMENT = 17
DEVICE_TYPE_BLOOD_PRESSURE = 18
DEVICE_TYPE_GEOCACHE = 19
DEVICE_TYPE_LEV = 20
DEVICE_TYPE_ENVIRONMENT = 25
DEVICE_TYPE_RACQUET = 26
DEVICE_TYPE_RUNNING_DYNAMICS = 30
DEVICE_TYPE_MUSCLE_OXYGEN = 31
DEVICE_TYPE_SHIFTING = 34
DEVICE_TYPE_BICYCLE_LIGHTS = 35
DEVICE_TYPE_EXTENDED_DISPLAY = 38
DEVICE_TYPE_RADAR = 40
DEVICE_TYPE_TRACKER = 41
DEVICE_TYPE_TIRE_PRESSURE = 48
DEVICE_TYPE_DROPPER = 115
DEVICE_TYPE_SUSPENSION = 116
DEVICE_TYPE_WEIGHT_SCALE = 119
DEVICE_TYPE_HEART_RATE = 120
DEVICE_TYPE_BIKE_SPEED_CADENCE = 121
DEVICE_TYPE_BIKE_CADENCE = 122
DEVICE_TYPE_BIKE_SPEED = 123
DEVICE_TYPE_STRIDE_SPEED = 124
DEVICE_TYPE_CORE_TEMP = 127

DEVICE_TYPE_NAMES = {
    1: "Sync",
    11: "Power Meter",
    15: "Multi-Sport Speed/Distance",
    16: "Controls Device",
    17: "Fitness Equipment",
    18: "Blood Pressure",
    19: "Geocache",
    20: "Light Electric Vehicle",
    25: "Environment",
    26: "Racquet",
    30: "Running Dynamics",
    31: "Muscle Oxygen",
    34: "Shifting",
    35: "Bicycle Lights",
    38: "Extended Display",
    40: "Radar",
    41: "Tracker",
    48: "Tire Pressure Monitor",
    115: "Dropper Seatpost",
    116: "Suspension",
    119: "Weight Scale",
    120: "Heart Rate",
    121: "Bike Speed/Cadence",
    122: "Bike Cadence",
    123: "Bike Speed",
    124: "Stride Speed/Distance",
    127: "Core Temperature",
}

MANUFACTURERS = {
    1: "Garmin",
    95: "Stryd",
}

BATTERY_STATUS_NAMES = {
    0: "Unknown",
    1: "New",
    2: "Good",
    3: "OK",
    4: "Low",
    5: "Critical",
    6: "Charging",
    7: "Invalid",
}


def profile_name(device_type: int) -> str:
    """Return a human-readable ANT+ profile name."""
    return DEVICE_TYPE_NAMES.get(device_type, f"Unknown Profile {device_type}")


def device_display_name(device) -> str:
    """Build a universal display name from broadcast metadata."""
    known_profiles = sorted(
        profile for profile in device.profiles if profile in DEVICE_TYPE_NAMES
    )
    manufacturer = device.manufacturer_name
    if manufacturer and manufacturer.startswith("ANT manufacturer "):
        manufacturer = None

    if len(known_profiles) == 1:
        profile = profile_name(known_profiles[0])
        return (
            f"{manufacturer} {profile} {device.device_id}"
            if manufacturer
            else f"{profile} {device.device_id}"
        )

    if len(known_profiles) > 1:
        return (
            f"{manufacturer} ANT+ {device.device_id}"
            if manufacturer
            else f"ANT+ {device.device_id}"
        )

    return (
        f"{manufacturer} ANT+ {device.device_id}"
        if manufacturer
        else f"ANT+ Device {device.device_id}"
    )


def device_model_name(device) -> str:
    """Build model text from all known profiles."""
    known_profiles = sorted(
        profile for profile in device.profiles if profile in DEVICE_TYPE_NAMES
    )
    if not known_profiles:
        return f"ANT+ ID {device.device_id}"
    return " + ".join(profile_name(profile) for profile in known_profiles)
