# Environment Configuration

This page describes environment variables used by must-tui, how they are resolved, and practical setup examples.

## Supported environment variables

must-tui uses the following environment variables:

- `MUST_LINK_BASE_URL`: Base URL of the MUST link server.
- `MUST_LINK_USERNAME`: Username used for authentication.
- `MUST_LINK_PASSWORD`: Password used for authentication.
- `MUST_TUI_MISSION`: The mission to use from the config file's `missions` (like `--mission`).
- `MUST_TUI_DATA_PROVIDER`: Overrides the MUST link data provider of the selected mission.
- `MUST_TUI_PLUGIN`: Overrides the selected mission's plugin; empty for no plugin (see [Mission plugins](plugins.md)).
- `MUST_TUI_MIB_SOURCE`: Replaces where the selected mission's MIB comes from; several sources are separated by `;`
  (see [MIB](user.md#mib)).
- `VERBOSE_DEBUG`: Optional debug toggle (`1` enables verbose debug logs).
- `XDG_CACHE_HOME`: Root directory for cache files.
- `XDG_CONFIG_HOME`: Root directory for the config file (default `~/.config`).

`XDG` stands for **Cross-Desktop Group**. `XDG_CACHE_HOME` is part of the XDG Base Directory Specification, which defines standard locations for user-specific files such as cache, configuration, and data.


## Resolution behavior

Credential lookup behavior:

1. Read from environment variables.
2. If missing (or empty), fall back to the config file: the path given with `--config`, or
   `$XDG_CONFIG_HOME/must-tui/config.json` (`~/.config/must-tui/config.json` by default). With a `missions`
   section, the selected mission's own value is used first, then the top-level one (see
   [Missions](user.md#missions)).

Each value is resolved on its own, so you can, for example, set the password as an environment variable and keep the base URL and username in the config file.

The config file uses its own lowercase keys, not the environment variable names:

| Environment variable | Config file key |
|----------------------|-----------------|
| `MUST_LINK_BASE_URL` | `base_url`      |
| `MUST_LINK_USERNAME` | `username`      |
| `MUST_LINK_PASSWORD` | `password`      |

The config file also accepts two optional keys that have no environment variable:

- `connect_timeout`: connection timeout in seconds when logging in (default `30`).
- `token`: a MUST link token that is used when the login request fails.

Cache database location:

- If `XDG_CACHE_HOME` is set:
  - `$XDG_CACHE_HOME/must-tui/parameters.sqlite3`
- If `XDG_CACHE_HOME` is not set:
  - `~/.cache/must-tui/parameters.sqlite3`

The recently used time ranges (the app starts with the most recent one) are saved per mission, in
`must-tui/<mission>/time_ranges.json`; with a config file without `missions`, next to the database in
`must-tui/time_ranges.json`. A MIB downloaded over HTTP(S) is kept in `must-tui/mib/<mission>/<hash>/`, one directory per source (`pcf.dat` and
`meta.json`). Deleting these files is harmless: the app then starts with the last day up to now.

## Example: temporary shell session

```bash
export MUST_LINK_BASE_URL="https://must.example.org"
export MUST_LINK_USERNAME="flight-user"
export MUST_LINK_PASSWORD="change-me"
export VERBOSE_DEBUG=1
export XDG_CACHE_HOME="$HOME/.cache"

uv run must-tui
```

## Example: add to your shell profile

Add these lines to `~/.zshrc` (or equivalent shell profile):

```bash
export MUST_LINK_BASE_URL="https://must.example.org"
export MUST_LINK_USERNAME="flight-user"
export XDG_CACHE_HOME="$HOME/.cache"
```

Then reload your shell:

```bash
source ~/.zshrc
```

Note: prefer entering secrets securely at runtime or through a secure secrets manager instead of storing passwords in shell profile files.

## Example: config-file fallback

If environment variables are not provided, create `~/.config/must-tui/config.json`:

```json
{
  "base_url": "https://must.example.org",
  "username": "flight-user",
  "password": "change-me"
}
```

Use the lowercase keys shown above. Keys named after the environment variables (such as `"MUST_LINK_BASE_URL"`) are ignored in the config file.

## Example: custom cache location

```bash
export XDG_CACHE_HOME="$HOME/work-cache"
uv run must-tui
```

With this configuration, cache will be stored at:

```text
$HOME/work-cache/must-tui/parameters.sqlite3
```

## Quick checks

Verify variables in the current shell:

```bash
env | grep -E 'MUST_LINK|MUST_TUI|VERBOSE_DEBUG|XDG_CACHE_HOME|XDG_CONFIG_HOME'
```

Check where the cache file should be:

```bash
echo "${XDG_CACHE_HOME:-$HOME/.cache}/must-tui/parameters.sqlite3"
```
