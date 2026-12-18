# must-tui

A terminal user interface application for MUST. MUST is the 'Mission Utility and Support Tools' framework which is used by most current spacecraft flight control teams at ESOC, DLR, and CNES. This TUI is a user friendly interface for user who prefer using a terminal.

## Features

- Fast and responsive CLI
- Cross-platform support
- Intuitive navigation

## Installation

```bash
uv tool install must-tui
```

## Usage

```bash
must-tui
```

For a window instead of the terminal, install the `gui` extra (`uv tool install 'must-tui[gui]'`) and run
`must-gui`; see `docs/gui.md`.

By default, plotting stays in the TUI. You can toggle to a separate interactive matplotlib window from the plot controls
or with `F2` when running in a graphical desktop session.

## Development

```bash
git clone https://github.com/IvS-KULeuven/must-tui
cd must-tui
uv venv
source .venv/bin/activate
uv sync
```

## License

MIT

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.
