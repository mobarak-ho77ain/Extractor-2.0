# Tally Extractor 2.0.0

Release date: 2026-06-19

## Changed

- Renamed the application branding to Tally Extractor.
- Renamed the packaged executable to `TallyExtractor.exe`.
- Renamed the production installer to `TallyExtractorSetup.exe`.
- Updated installer shortcuts, registry metadata, Apps & Features entry, and launch text.
- Moved runtime configuration to `%APPDATA%\TallyExtractor\config`.
- Moved logs to `%LOCALAPPDATA%\TallyExtractor\logs\TallyExtractor.log`.
- Set the default export folder to `Documents\Tally Extractor\Exports`.
- Added config migration from the previous install-local `config\config.json` location.

## Installer Notes

- Python and application libraries are bundled into the executable by PyInstaller.
- Tally Prime remains an external requirement for live extraction.
- User settings are preserved on upgrade because installer-seeded config files are copied only when missing.
- Endpoint Central deployment uses `TallyExtractorSetup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART`.
