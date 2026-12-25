Reuse cached Simple API responses when generating ``pylock.toml`` after resolution.
This avoids repeated downloads and cache deserialization warnings
for indexes that vary their responses by the HTTP ``Accept`` header.
