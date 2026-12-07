-- Creative Sound Blaster AE-X, for WirePlumber 0.4 (Debian 12, Ubuntu 24.04 and older):
-- make the rear output (RCA / 3.5 mm) the preferred AE-X sink, then the front panel,
-- then S/PDIF. WirePlumber 0.5+ uses 51-aex-priority.conf instead.
-- install.sh puts this in /etc/wireplumber/main.lua.d/ only when WirePlumber is 0.4.
local aex = "alsa_output.usb-Creative_Technology_Ltd_Sound_Blaster_AE-X_*."
for suffix, prio in pairs({ rear = 1500, front = 1000, ["spdif-out"] = 900 }) do
  table.insert(alsa_monitor.rules, {
    matches = { { { "node.name", "matches", aex .. suffix } } },
    apply_properties = { ["priority.session"] = prio, ["priority.driver"] = prio },
  })
end
