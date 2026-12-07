# MQTT Integration with Home Assistant

The WebUI can automatically publish tracker locations to Home Assistant via MQTT with **zero manual configuration** thanks to MQTT Discovery.

## Why MQTT?

- **Zero Configuration**: Devices appear in HA automatically via MQTT Discovery
- **Simpler**: No custom integration to install or maintain
- **Reliable**: Uses standard MQTT protocol with QoS 1 delivery
- **Flexible**: Easy to configure sensors, automations, and device trackers in HA
- **Decoupled**: WebUI handles all the Google API complexity

## Quick Start

### 1. Install MQTT Broker (if needed)

```bash
# Using Docker
docker run -d --name=mosquitto \
  -p 1883:1883 \
  -v mosquitto_data:/mosquitto/data \
  -v mosquitto_config:/mosquitto/config \
  eclipse-mosquitto:2
```

Or use the **Mosquitto broker** add-on in Home Assistant.

### 2. Configure WebUI

Add to your `.env` file:

```bash
MQTT_HOST=homeassistant.local    # Your HA or broker IP
MQTT_PORT=1883                    # Default MQTT port
MQTT_USERNAME=homeassistant       # Optional
MQTT_PASSWORD=yourpassword        # Optional
```

### 3. Configure Home Assistant

Add to `configuration.yaml`:

```yaml
mqtt:
  broker: localhost  # or your broker IP
  port: 1883
  username: homeassistant
  password: yourpassword
```

### 4. Restart Both Services

```bash
docker-compose restart  # WebUI
# Then restart Home Assistant
```

### 5. That's It!

After the first location update (poll or locate), devices will **automatically appear** in Home Assistant:

- Go to **Settings** → **Devices & Services** → **MQTT**
- You'll see "Google Find My Tools WebUI+MQTT" as a parent device
- Each tracker appears as a child device with:
  - **Device Tracker**: For location/zone automations
  - **7 Sensors**: Last Location, Last Seen, Location Status, Accuracy, Battery, Source, Discarded Coarse Fix
  - **1 Number**: Poll Interval (60–86400 seconds)
  - **3 Buttons**: Locate Now, Play Sound, Stop Sound

This matches the functionality of the custom Google Find My integration, but uses standard MQTT auto-discovery.

## What Gets Created

### WebUI Device

A parent device representing the WebUI itself:
- **Name**: Google Find My Tools WebUI+MQTT
- **Manufacturer**: Google Find My Tools
- **Model**: WebUI+MQTT
- **Configuration URL**: Link to your WebUI
- **WebUI** (binary sensor, Diagnostic): `online` while the WebUI is connected
  to the broker, `offline` when it stops. Uses MQTT Last Will so an unexpected
  shutdown still flips it to `offline`.
- **Google account** (sensor): the signed-in email address, or
  `Sign in required` when there is no usable Google account. It appears in the
  device's main Sensors section (HA's sensor platform does not accept the
  `config` entity category). Attributes show
  `signed_in`, `shared_key_ready` (end-to-end encryption confirmed),
  `auth_store_ok`, `needs_sign_in`, `needs_e2ee_confirmation`, the presence of
  each credential (`username_present`, `aas_token_present`,
  `fcm_credentials_present`, `shared_key_present`, `owner_key_present`) and
  `api_queue_waiting` (requests queued behind the account-wide throttle).

### Per-Tracker Device

Each Google Find My tracker gets its own device with the same sensors as the custom integration:

**Sensors:**
- **Last Location**: Human-readable coordinates (e.g., "-34.429333, 150.888143")
- **Last Seen**: Timestamp of last location report (device class: timestamp)
- **Location status**: OK (within 30 min), STALE (30 min - 24 hrs), OLD (> 24 hrs)
- **Accuracy**: Location accuracy in meters
- **Battery**: Battery percentage (if available)
- **Source**: Whether update came from "poll", "locate", or "manual"
- **Discarded coarse fix**: "Not applicable" - the WebUI has no accuracy gate, so it never discards a coarse fix

**Buttons:**
- **Locate now**: Trigger an immediate location request
- **Play sound**: Make the tracker play a sound
- **Stop sound**: Stop the tracker from playing a sound

**Device Tracker:**
- GPS coordinates for use in automations, zones, and maps

### Per-Phone Device

Android phones on the account are listed in the WebUI and get their own HA
device, but with a deliberately smaller entity set than a tracker:

**Buttons:**
- **Play sound**: Ring the phone
- **Stop sound**: Stop ringing it

Phones do **not** get a device tracker, location sensors, a Locate now button,
or a poll interval. Google's Spot locate path used by this app cannot address
a phone: a phone has no canonical Spot UUID and no encrypted identity key, so
only the sound action (which accepts the phone's Android ID) works. Ringing is
always an explicit button press - nothing polls a phone automatically.

A phone's discovery config is published (and re-published, so a deleted HA
device comes back) whenever the WebUI's Devices page loads a real device list.

## How It Works

### MQTT Discovery

The WebUI uses Home Assistant's [MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery) protocol:

1. **On Startup**: WebUI publishes a discovery config for itself and publishes `online` to `googlefindmy/webui/status`
2. **On Every Location**: For each tracker, (re)publishes discovery configs and then the state update. Re-publishing on every update is deliberate: deleting the device in Home Assistant does not undo the retained location message, so it also makes a deleted tracker reappear on the next poll/locate.

Discovery messages are published to:
```
homeassistant/device/googlefindmy_webui/config
homeassistant/device_tracker/googlefindmy_<device>_tracker/config
homeassistant/sensor/googlefindmy_<device>_accuracy/config
homeassistant/sensor/googlefindmy_<device>_last_seen/config
homeassistant/sensor/googlefindmy_<device>_location_status/config
homeassistant/sensor/googlefindmy_<device>_battery/config
homeassistant/sensor/googlefindmy_<device>_source/config
homeassistant/sensor/googlefindmy_<device>_discarded_coarse_fix/config
homeassistant/number/googlefindmy_<device>_poll_interval/config
homeassistant/button/googlefindmy_<device>_{locate_now,play_sound,stop_sound}/config
```

### Topic Structure

State updates are published to:
```
googlefindmy/<sanitized_device_name>/location
googlefindmy/webui/status
googlefindmy/webui/google_account
googlefindmy/webui/google_account/attributes
```

Example: `googlefindmy/Michael_s_Wallet/location`

Payload format:
```json
{
  "device_id": "6b0f41b7-0000-2ef9-ac1c-089e082ea830",
  "device_name": "Michael's Wallet",
  "latitude": -34.4293329,
  "longitude": 150.8881427,
  "accuracy": 32.16,
  "gps_accuracy": 32.16,
  "last_seen": "2026-12-05T13:56:32+00:00",
  "battery_level": null,
  "source": "poll",
  "is_own_report": true,
  "status": "LAST_KNOWN",
  "status_id": 1,
  "last_location": "-34.429333, 150.888143",
  "location_status": "OK",
  "discarded_coarse_fix": "Not applicable"
}
```

Home Assistant derives the device tracker state (a zone such as `home`, or
`not_home`) from `latitude`/`longitude`/`gps_accuracy`; there is deliberately
no `state_topic` or `value_template` on the tracker, because either would
override the zone calculation with a literal state.

### Command Topics

Button presses from Home Assistant are sent to command topics:
```
googlefindmy/<sanitized_device_name>/locate_now
googlefindmy/<sanitized_device_name>/play_sound
googlefindmy/<sanitized_device_name>/stop_sound
```

The WebUI subscribes to these topics and executes the corresponding actions when messages are received.

## Example Automations

### Notify When Device Leaves Home

```yaml
automation:
  - alias: "Michael Left Home"
    trigger:
      - platform: state
        entity_id: device_tracker.michael_s_wallet
        from: "home"
        to: "not_home"
    action:
      - service: notify.mobile_app_michael_phone
        data:
          message: "Michael's wallet left home!"
```

### Low Battery Alert

```yaml
automation:
  - alias: "Tracker Battery Low"
    trigger:
      - platform: numeric_state
        entity_id: sensor.michael_s_wallet_battery
        below: 20
    action:
      - service: notify.mobile_app_michael_phone
        data:
          message: "Michael's wallet battery is below 20%"
```

### Poor Location Accuracy Warning

```yaml
automation:
  - alias: "Poor Location Accuracy"
    trigger:
      - platform: numeric_state
        entity_id: sensor.michael_s_wallet_accuracy
        above: 100
    action:
      - service: notify.mobile_app_michael_phone
        data:
          message: "Michael's wallet location accuracy is poor (>100m)"
```

### Track Last Update Time

```yaml
sensor:
  - platform: template
    sensors:
      michael_wallet_last_update:
        friendly_name: "Michael's Wallet Last Update"
        value_template: >
          {{ relative_time(state_attr('sensor.michael_s_wallet_last_seen', 'timestamp')) }}
        icon_template: mdi:clock-outline
```

### Auto-Locate When Status Becomes Stale

```yaml
automation:
  - alias: "Auto-Locate Stale Tracker"
    trigger:
      - platform: state
        entity_id: sensor.michael_s_wallet_location_status
        to: "STALE"
    action:
      - service: button.press
        target:
          entity_id: button.michael_s_wallet_locate_now
      - service: notify.mobile_app_michael_phone
        data:
          message: "Michael's wallet location was stale, triggered a locate"
```

### Play Sound When Tracker Not Found

```yaml
automation:
  - alias: "Help Find Lost Wallet"
    trigger:
      - platform: state
        entity_id: input_boolean.looking_for_wallet
        to: "on"
    action:
      - service: button.press
        target:
          entity_id: button.michael_s_wallet_play_sound
      - delay: "00:00:30"
      - service: button.press
        target:
          entity_id: button.michael_s_wallet_stop_sound
      - service: input_boolean.turn_off
        target:
          entity_id: input_boolean.looking_for_wallet
```

## Manual Configuration (Alternative)

If you prefer manual configuration instead of auto-discovery:

### Disable Discovery

The WebUI always publishes discovery configs. To use manual configuration, simply ignore the auto-created entities in HA and create your own:

### Manual MQTT Sensors

```yaml
mqtt:
  sensor:
    - name: "Michael's Wallet Location"
      state_topic: "googlefindmy/Michael_s_Wallet/location"
      value_template: "{{ value_json.latitude }},{{ value_json.longitude }}"
      json_attributes_topic: "googlefindmy/Michael_s_Wallet/location"
      unit_of_measurement: "°"
      icon: mdi:map-marker

    - name: "Michael's Wallet Battery"
      state_topic: "googlefindmy/Michael_s_Wallet/location"
      value_template: "{{ value_json.battery_level }}"
      unit_of_measurement: "%"
      device_class: battery
      icon: mdi:battery
```

## Troubleshooting

### Devices Not Appearing

1. **Check WebUI logs**:
   ```bash
   docker-compose logs | grep -i mqtt
   ```
   Look for:
   - "MQTT client connected successfully"
   - "Published MQTT Discovery config for WebUI"
   - "Published MQTT Discovery config for <device_name>"

2. **Verify MQTT broker is accessible**:
   ```bash
   mosquitto_sub -h homeassistant.local -u homeassistant -P password -v -t '#'
   ```

3. **Check HA MQTT integration**:
   - Go to Settings → Devices & Services → MQTT
   - Verify the integration is loaded
   - Check for errors in the integration

4. **Verify discovery topics**:
   ```bash
   mosquitto_sub -h homeassistant.local -u homeassistant -P password -v -t 'homeassistant/#'
   ```
   You should see config messages for each device.

### Location Updates Not Appearing

1. **Check state topics**:
   ```bash
   mosquitto_sub -h homeassistant.local -u homeassistant -P password -v -t 'googlefindmy/+/location'
   ```

2. **Verify WebUI is publishing**:
   Check logs for "Published location for <device_name>"

3. **Check HA MQTT sensor state**:
   In Developer Tools → States, search for your sensor entities

### Entities Showing as Unavailable

1. **Check MQTT connection**: WebUI must be connected to the broker
2. **Verify retained messages**: Discovery configs use retain=True
3. **Check entity unique IDs**: Must not conflict with existing entities

### Multiple Devices with Same Name

If you have devices with the same name in different Google accounts, they'll conflict. Use different `MQTT_TOPIC_PREFIX` values:

```bash
# Account 1
MQTT_TOPIC_PREFIX=googlefindmy_account1

# Account 2
MQTT_TOPIC_PREFIX=googlefindmy_account2
```

## Advanced Configuration

### Custom Topic Prefix

```bash
MQTT_TOPIC_PREFIX=my_findmy
```

Devices will appear as `my_findmy_Michael_s_Wallet` instead of `googlefindmy_Michael_s_Wallet`.

### MQTT Over TLS

For secure connections, configure your MQTT broker with TLS and use:

```bash
MQTT_HOST=homeassistant.local
MQTT_PORT=8883  # TLS port
```

### QoS Settings

The WebUI uses QoS 1 for all messages (at least once delivery). This ensures messages are not lost but may be delivered multiple times.

### Retained Messages

All messages use `retain=True`:
- Discovery configs: Persist on broker, HA sees them on restart
- State updates: Last known location is always available

## Security Notes

- MQTT credentials are stored in `.env` (never committed to git)
- Use a dedicated MQTT user with limited permissions
- Consider using TLS/SSL for MQTT connections
- Discovery configs are retained on the broker (delete manually if needed)
- The WebUI does not store MQTT credentials in the database

## Integration with Other Services

### Use Both MQTT and HTTP Forwarding

You can use MQTT for HA and HTTP forwarding for other services (Traccar, etc.) simultaneously. They're independent.

### Combine with Traccar

If you're also using Traccar:
- Use MQTT for direct HA integration
- Use Traccar for location history, geofencing, etc.
- Both can receive the same location updates

## Performance

- Discovery messages are published once per device (cached in memory)
- Subsequent updates only publish state changes
- No polling overhead - WebUI pushes updates when they occur
- Retained messages mean HA gets latest state on restart
- QoS 1 ensures reliable delivery

## Limitations

- Requires MQTT broker (e.g., Mosquitto)
- Discovery messages are retained on the broker
- No support for MQTT over WebSocket (only TCP)
- Battery level only available if Google Find My Device reports it
- Phones support ringing only; this app cannot read a phone's location (that needs Google's separate Find My Device `android_device_manager` path)
- All devices share the same MQTT connection

## Related Documentation

- [Home Assistant MQTT Integration](https://www.home-assistant.io/integrations/mqtt/)
- [MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery)
- [Mosquitto MQTT Broker](https://mosquitto.org/)
- [WebUI Configuration](README.md)
