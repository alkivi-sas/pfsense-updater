# pfsense-updater

Drive pfSense firewall upgrades over SSH, idempotently, across a fleet.

## Status

Demonstrator. This is an extract of an internal tool used in production,
republished without its production plumbing: the internal version reads its
firewall inventory from a fleet database and its SSH key from a secret manager,
and reports progress into a ticketing system. This extract reads a YAML file and
environment variables instead. It is meant to show the approach, not to be
deployed as-is.

## Why SSH and not the API

pfSense has no first-party management API. The REST API v2 that exists is a
third-party package that has to be installed on every firewall, which is not
something you want to do on production equipment you are paid to keep up.

So the state has to be read from somewhere else. This tool reads it from the
output of commands: `pfSense-upgrade -d -c` reports whether an upgrade is
pending through its *exit code* (0 = up to date, 2 = upgrade available) and the
target version has to be scraped out of the last line of stdout. Everything
else — boot environment listing, release train pinning — goes through two small
PHP helpers that do return JSON.

The interesting part of this repo is therefore not the SSH plumbing. It is what
it takes to get read-compare-act behaviour out of a system that offers no
structured way to read its state, and that reboots in the middle of the
operation.

## Install

```bash
pip install -e .
# optional, for cross-run idempotence markers:
pip install -e '.[redis]'
```

## Configuration

Copy `.env.example` to `.env` and fill it in, then write an inventory based on
`examples/config.example.yaml`.

| Variable | Meaning |
|---|---|
| `PFSENSE_SSH_KEY_PATH` | Ed25519 private key authorised on the firewalls (required) |
| `PFSENSE_SSH_USER` | SSH user, default `root` |
| `PFSENSE_WANTED_TRAIN` | Release train to pin, as named by `pkg_manager.php --list` |
| `PFSENSE_BOOT_ENV_KEEP` | Comma-separated boot environment versions to keep |
| `REDIS_URL` | Optional. Without it, idempotence markers are in-process only |

## Usage

```bash
# Read-only: which firewalls have an upgrade pending?
pfsense-updater check --inventory inventory.yaml

# Pre-stage: GC boot environments, pin the train, fetch packages.
# Safe to run repeatedly — guarded by a 7-day marker.
pfsense-updater prepare --inventory inventory.yaml

# The real thing. Reboots the firewall.
pfsense-updater upgrade --inventory inventory.yaml --firewall gateway.site-a --no-dry
```

Without `--no-dry`, `upgrade` reads state and reports what it would do, but
skips every step that changes the firewall.

## How idempotence is obtained

Four mechanisms, in increasing order of scope:

- **Selective action.** Boot environments are listed, compared against the keep
  list, and only the extra *inactive* ones are deleted. An unexpected active one
  is reported and left alone rather than forced.
- **Read before act.** The release train is only activated after checking it
  exists in `pkg_manager.php --list`.
- **Wait for quiescence.** Every state-changing step first calls `wait_for_it()`,
  which blocks until no `pfSense-upgrade` or `certctl` process is running. Acting
  while one is in flight corrupts the package database.
- **Pipeline-level marker.** `prepare` is guarded as a whole by a keyed marker
  with a 7-day TTL. Re-running within the window is a no-op, so a campaign can be
  staged over several passes without re-fetching packages.

The reboot is what makes this awkward: `wait_for_reboot()` waits for the box to
stop answering, then `wait_for_ping()` waits for it to answer again, which is the
only available signal that the upgrade landed.

## External dependency

`update_trains()` and `clean_boot_environnements()` shell out to two PHP helpers
that must already be present on each firewall at `/opt/helpers/`. **They are not
in this repo** — they are deployed out of band. Without them, those two commands
will fail; `check` still works.

The contract is small enough to reimplement:

| Command | Output |
|---|---|
| `php /opt/helpers/manage_bootenv.php --list` | JSON array of `{name, version, status}`, where `status` is `Inactive` for a boot environment that can be deleted |
| `php /opt/helpers/manage_bootenv.php --delete=<name>` | Deletes one boot environment |
| `php /opt/helpers/pkg_manager.php --list` | JSON array of `{name, ...}` release trains |
| `php /opt/helpers/pkg_manager.php --activate=<name>` | Pins the firewall to a release train |

## Known limitations

These are real and worth stating plainly, since they are the shape of the
problem rather than accidents:

- **Upgrade detection is stdout parsing.** `check_upgrade_availability()` matches
  the exact English strings `"Your system is up to date"` and
  `"<version> version of pfSense is available"`. A locale change, or Netgate
  rewording the message, breaks detection silently. There is no supported
  machine-readable alternative.
- **The pending version is returned as a side effect.** `check_upgrade_availability()`
  returns a bool and sets `upgrade_version` on the instance. Callers must read
  the attribute after the call, which is easy to get wrong.
- **No structured error reporting.** Every primitive collapses failure to
  `False` and a log line. The caller cannot tell "unreachable" from "command
  failed" without reading the logs.
- **`wait_for_it()` can block forever.** It has no maximum retry count, unlike
  the ping helpers.
- **Reboot detection is a heuristic.** If the firewall reboots and comes back
  faster than the polling interval, `wait_for_reboot()` misses the window and
  waits out its full retry budget.
- **No concurrency.** Firewalls are upgraded one after another.

## Licence

MIT.
