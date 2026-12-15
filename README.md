# XcodeMCPKit

XcodeMCPKit runs Xcode's MCP tools through one server, using saved workspace
models in an owned headless process.

## Requirements

- An Apple silicon Mac running macOS 15.4+
- An Xcode installation with native MCP tools
- [Homebrew](https://brew.sh/) or [mise](https://mise.jdx.dev/) for packaged installations

## Quick start

### Install

For a new installation, use Homebrew or [pin a release with mise](#install-with-mise).

```bash
brew install lynns-lab/tap/xcode-mcpkit
```

> [!NOTE]
> If you previously installed XcodeMCPKit with the shell installer or from source,
> run this command once to migrate to Homebrew, even if you have already run `brew install`:
>
> ```bash
> curl -fsSL https://raw.githubusercontent.com/lynns-lab/homebrew-tap/5c7f776c81e8e520a481be34e46b3935c7e8d415/scripts/install-homebrew.sh | /bin/bash -s -- xcode-mcpkit
> ```
>
> Restart the server and connected MCP clients afterward.

With Homebrew set up, no additional `PATH` setting is needed.

### Start the server

```bash
xcode-mcp-server
```

Keep this terminal open while using MCP. Workspace operations work with Xcode
closed. Daily crash checks use Apple's `mcpbridge` and require a running GUI
Xcode with App Store Connect access. The separately named Organizer crash tools
provide screen-driven collection when explicitly requested.

To automatically allow the bridge's and other agents' MCP connections to Xcode,
start the server with `--auto-approve`:

```bash
xcode-mcp-server --auto-approve
```

Grant macOS Accessibility access to the server's host process when prompted.
Headless operations do not need this monitor.

### Connect your MCP client

In another terminal, run the command for your client.

**Codex**

```bash
codex mcp add xcode --url http://localhost:8765/mcp
```

**Claude Code**

```bash
claude mcp add --transport http xcode http://localhost:8765/mcp
```

For other MCP clients, connect to `http://localhost:8765/mcp` using Streamable HTTP.

<details>
<summary>Replacing an existing MCP registration</summary>

If your client already has an `xcode` registration, remove it before running the
connection command above:

```bash
codex mcp remove xcode
# Or, for Claude Code:
claude mcp remove xcode
```

Restart clients that are already running after changing their configuration.

</details>

## Install with mise

Choose a [release](https://github.com/lynns-lab/XcodeMCPKit/releases) that
includes `xcode-mcpkit-darwin-arm64.tar.gz`. Replace `X.Y.Z` with the version
without its leading `v` in your project's `mise.toml`. If you already use
`github:lynnswap/XcodeMCPKit`, rename that tool key to
`github:lynns-lab/XcodeMCPKit` before updating the lockfile.

```toml
[tools."github:lynns-lab/XcodeMCPKit"]
version = "X.Y.Z"
asset_pattern = "xcode-mcpkit-darwin-arm64.tar.gz"
bin_path = "bin"
strip_components = 0
```

From the project directory, lock the version and check the archive checksum
in `mise.lock` against `SHA256SUMS.txt` from the same release.

```sh
mise lock --platform macos-arm64 github:lynns-lab/XcodeMCPKit
mise install --locked github:lynns-lab/XcodeMCPKit
mise exec -- xcode-mcp-server
```

Keep the server running and [connect your MCP client](#connect-your-mcp-client).
Commit `mise.toml` and `mise.lock` to share the version with your team. To
upgrade, stop the server, change the version, repeat the commands above and
restart connected clients. To uninstall that version, run
`mise uninstall github:lynns-lab/XcodeMCPKit@X.Y.Z`.

## Other installation options

<details>
<summary>Build from source</summary>

To build `main` locally, use a Swift 6.3+ toolchain and install it in a separate
directory:

```bash
git clone https://github.com/lynns-lab/XcodeMCPKit.git
cd XcodeMCPKit
swift run -c release xcode-mcp-install --bindir "$HOME/.local/opt/xcode-mcpkit-dev/bin"
```

Stop any running server, then start this build by its full path:

```bash
"$HOME/.local/opt/xcode-mcpkit-dev/bin/xcode-mcp-server"
```

Connect your client using the HTTP commands in Quick start. No `PATH` change is
needed. The two commands and `XcodeMCPNativeHost.app` are installed together;
keep the helper app beside the commands.

Without `--bindir`, the source installer defaults to `~/.local/bin` and replaces
the existing server and helper there, including links created by the Homebrew migration.
Using a separate directory keeps development builds independent of that installation.

The installer also accepts `--prefix directory` to install into its `bin`
subdirectory. Run `swift run -c release xcode-mcp-install --help` for details.

</details>

<details>
<summary>Migration from a custom installation directory</summary>

For an old custom location, use the same `--prefix` or `--bindir`; for example:

```bash
curl -fsSL https://raw.githubusercontent.com/lynns-lab/homebrew-tap/5c7f776c81e8e520a481be34e46b3935c7e8d415/scripts/install-homebrew.sh | /bin/bash -s -- xcode-mcpkit --bindir /path/to/bin
```

Only the specified old installation directory is migrated. If you keep copies
in multiple locations, repeat the migration with each location's `--bindir`.

</details>

## Update or uninstall a Homebrew installation

If you installed from `lynnswap/tap`, keep that local tap name. Run
`brew tap --custom-remote lynnswap/tap https://github.com/lynns-lab/homebrew-tap.git`
once, then use `lynnswap/tap` in place of `lynns-lab/tap` in the commands below.

Stop the server before updating, then start it again:

```bash
brew update
brew upgrade lynns-lab/tap/xcode-mcpkit
xcode-mcp-server
```

To uninstall, stop the server and run `brew uninstall xcode-mcpkit`.

## Documentation

- [Configuration](Docs/configuration.md)
- [Workspace and tool usage](Docs/usage.md)
- [Troubleshooting](Docs/troubleshooting.md)
- [Migration guides](Docs/migrations/README.md)
- [Development and architecture](Docs/README.md)

## License

[MIT](LICENSE)
