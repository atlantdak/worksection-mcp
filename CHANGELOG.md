# Changelog

Versions follow [Semantic Versioning](https://semver.org). Before 1.0, a minor version may
change behaviour; such changes are marked **Breaking**.

## 0.2.0

### Added

- Web mode: the server works through an ordinary Worksection sign-in when there is no API
  access. Sign in once with `worksection-mcp login`; the session is renewed automatically.
- `AUTH_MODE=auto`, the new default: an API key selects `admin_key`, an OAuth client id
  selects `oauth`, otherwise `web`.
- Failed tool calls are marked as errors for the client, besides carrying the error text.

### Changed

- **Breaking:** the settings file is now `~/.worksection-mcp/.env`. A `.env` in the current
  directory is no longer read: MCP clients start servers inside whatever project is open, and
  that project could have changed the server's settings.
- **Breaking:** a missing `WORKSECTION_API_KEY` selects web mode instead of stopping the
  server. Set `AUTH_MODE=admin_key` to keep the strict check.

## 0.1.0

- First version: the Worksection API over an admin key or OAuth2.
