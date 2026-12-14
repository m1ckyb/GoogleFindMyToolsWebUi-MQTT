# Upstream Merge Summary

## Changes Successfully Cherry-Picked

### SVG Logo Update (v2026.12.4)
Successfully merged upstream commits:
- `c36777c`: Redrawn logo as SVG, icons regenerated from it
- `5855ba4`: Web UI and README use the SVG logo

**Changes:**
- Added new SVG logo file (`webui/static/logo.svg`)
- Updated all logo references from PNG to SVG format:
  - `README.md` - header logo
  - `webui/templates/base.html` - sidebar, mobile topbar, and drawer logos
  - Updated favicon to use SVG format
- Regenerated PNG versions from SVG for better quality
- Benefits: Scalable vector format, smaller file size (820 bytes vs 19KB), better quality at all sizes

## Changes Considered But Not Merged

### 1. Update Checker Feature (ca08fb3)
**What it does:** Shows "Update available" chip in footer when a new version is available on GitHub

**Why not merged:**
- Requires changes to core files (config.py, main.py, templating.py) that conflict with our MQTT implementation
- Would require significant refactoring to adapt to our architecture
- Nice-to-have feature, not essential for core functionality

### 2. Phone Location Tracking (ffb3160, 543811a, etc.)
**What it does:** Adds actual GPS location tracking for phones via FCM, showing battery, WiFi, SIM status

**Why not merged:**
- **Fundamental architectural difference**: Our fork uses ring-only phone support via FMD gRPC service
- Upstream uses Nova API with phone_status.py for full location tracking
- Would require complete rewrite of our phone handling (FmdApi/fmd_client.py)
- Our ring-only approach is simpler, more reliable, and works well for the use case

### 3. MQTT Bridge Architecture (a03de8c)
**What it does:** Implements MQTT as a forwarding endpoint type with bridge architecture

**Why not merged:**
- **Fundamental architectural difference**: Our fork uses standalone MQTT publisher (mqtt_publisher.py)
- Upstream approach: MQTT is one of many forwarding destinations
- Our approach: MQTT is a separate integration with its own polling UI
- Our per-device MQTT polling controls provide better UX for MQTT users
- Would require complete rewrite of our MQTT implementation

### 4. Phone Status UI (6679e4f)
**What it does:** Moves phone status chips (battery, WiFi, SIM) under device name in table view

**Why not merged:**
- Depends on phone location tracking feature we don't have
- We don't have `_phone_status.html` template
- Not applicable to our ring-only phone implementation

### 5. Markercluster Fix (1dbe6d0)
**What it does:** Updates to markercluster 2.0 global build

**Why not merged:**
- Our fork doesn't use markercluster library
- Not relevant to our implementation

## Architectural Differences

### Phone Support
**Our Fork:**
- Ring-only via FMD gRPC service (`google.internal.fmd.FmdApiService`)
- Uses Android ID extracted from `phoneInformationField1`
- Simple, reliable, works well
- Phones appear in MQTT as ring-only devices

**Upstream:**
- Full location tracking via Nova API
- Uses `androidId` field directly from proto
- Phones report battery, WiFi, SIM, and location over FCM
- More complex but provides more features

### MQTT Implementation
**Our Fork:**
- Standalone `mqtt_publisher.py` module
- Separate `mqtt_poller.py` for per-device polling
- UI controls directly on each device card
- Topics based on device_id (stable across renames)
- User-friendly per-device configuration

**Upstream:**
- MQTT as a forwarding endpoint type
- `mqtt_bridge.py` manages long-lived connections
- Discovery tied to endpoint configuration
- Different topic structure
- No separate polling UI

## Conclusion

We successfully cherry-picked the SVG logo update which improves visual quality without any conflicts.

The other upstream features were not merged because they represent fundamentally different architectural approaches:
- **Phone tracking**: Our ring-only approach vs upstream's full location tracking
- **MQTT architecture**: Our standalone publisher with polling UI vs upstream's forwarding endpoint approach

These architectural differences are intentional and reflect different design goals:
- Our fork prioritizes simplicity, reliability, and user-friendly MQTT configuration
- Upstream prioritizes comprehensive phone tracking features and unified forwarding

Our implementation is stable, tested, and works well for the MQTT + ring-only phone use case. Merging the upstream changes would require significant refactoring and could break our working implementation.

## Version History

- **v2026.12.4**: SVG logo update
- **v2026.12.3**: MQTT polling UI controls
- **v2026.12.2**: MQTT topic stability fix
- **v2026.12.1**: Phone renaming support
- **v2026.12.0**: Initial MQTT integration with phone support
