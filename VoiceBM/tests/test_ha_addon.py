#!/usr/bin/env python3
"""
Tests for the Home Assistant add-on packaging.

Nothing here exercises VoiceBM's behaviour; it pins the parts of the add-on
that fail SILENTLY. A misspelled key in the s6 service tree does not raise —
the service simply never starts, and the add-on log shows six roles where
seven were expected. An options key with no matching schema entry is dropped by
Supervisor, so the setting appears in the UI and does nothing. Both are the kind
of bug you find weeks later, from behaviour, which is exactly what a cheap test
should catch instead.
"""

import pathlib

import pytest

yaml = pytest.importorskip("yaml")

REPO = pathlib.Path(__file__).resolve().parents[2]
ADDONS = sorted(REPO.glob("addon-*/config.yaml"))
MAIN = REPO / "addon-voicebm"
S6 = MAIN / "rootfs/etc/s6-overlay/s6-rc.d"

pytestmark = pytest.mark.skipif(
    not ADDONS, reason="add-on directories are not present in this checkout"
)


def _load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_repository_descriptor_is_present_and_valid():
    """Without repository.yaml at the root, 'Add repository' in Home Assistant
    fails with nothing but a generic error."""
    repo = _load(REPO / "repository.yaml")
    assert repo["name"]
    assert repo["url"].startswith("https://")


@pytest.mark.parametrize("config_path", ADDONS, ids=lambda p: p.parent.name)
def test_addon_config_has_the_keys_supervisor_requires(config_path):
    cfg = _load(config_path)
    for key in ("name", "version", "slug", "description", "arch"):
        assert cfg.get(key), f"{config_path.parent.name} is missing '{key}'"
    assert isinstance(cfg["arch"], list) and cfg["arch"]
    # Quoted in the YAML on purpose: an unquoted 2.10 would parse as a float and
    # Supervisor compares versions as strings.
    assert isinstance(cfg["version"], str)


@pytest.mark.parametrize("config_path", ADDONS, ids=lambda p: p.parent.name)
def test_every_option_has_a_schema_entry(config_path):
    """Supervisor validates options against the schema and DISCARDS anything
    unlisted, so an option without a schema entry is a control that silently
    does nothing."""
    cfg = _load(config_path)
    options = set(cfg.get("options") or {})
    schema = set(cfg.get("schema") or {})
    assert options - schema == set(), "options with no schema entry"
    # The reverse is allowed only for genuinely optional settings, which are
    # written with a trailing '?' in the schema.
    for key in schema - options:
        assert str((cfg["schema"])[key]).rstrip().endswith("?"), (
            f"schema key '{key}' has no default and is not marked optional"
        )


@pytest.mark.parametrize("config_path", ADDONS, ids=lambda p: p.parent.name)
def test_build_file_covers_every_declared_architecture(config_path):
    build = _load(config_path.parent / "build.yaml")
    cfg = _load(config_path)
    assert set(cfg["arch"]) <= set(build["build_from"]), (
        "an architecture is declared with no base image to build it from"
    )


def test_the_two_addons_do_not_claim_the_same_host_port():
    """The proxy owns 10300 because that is what Home Assistant must point at;
    the raw ASR is moved to 10301. If they collided, one add-on would fail to
    start with a port conflict — or worse, the pipeline would end up on the ASR
    and skip identity resolution entirely."""
    host_ports = []
    for config_path in ADDONS:
        for _container, host in (_load(config_path).get("ports") or {}).items():
            if host is not None:
                host_ports.append(host)
    assert len(host_ports) == len(set(host_ports)), f"duplicate host ports: {host_ports}"


def test_the_asr_is_never_the_pipeline_endpoint():
    """The ASR add-on must not advertise itself over zeroconf: Home Assistant
    would offer the raw ASR as a speech-to-text option, and anyone selecting it
    would get transcripts with no identity attached."""
    run_sh = (REPO / "addon-voicebm-asr/run.sh").read_text(encoding="utf-8")
    assert 'export STT_ZEROCONF=""' in run_sh


@pytest.mark.parametrize("config_path", ADDONS, ids=lambda p: p.parent.name)
def test_every_option_and_port_is_described_to_the_user(config_path):
    """An option with no translation shows in the UI as its raw key and no
    help text. That is not a crash, so nothing reports it — but the options
    panel is the ONLY documentation most people read, and half of these
    settings (the speaker model above all) are destructive to get wrong."""
    cfg = _load(config_path)
    translations_path = config_path.parent / "translations/en.yaml"
    if not translations_path.is_file():
        pytest.skip("no translations for this add-on")
    translations = _load(translations_path)

    described = set((translations.get("configuration") or {}))
    assert set(cfg.get("options") or {}) - described == set(), (
        "options with no entry in translations/en.yaml"
    )

    # Ports too: an undescribed port in the Network panel is a number with no
    # indication of what opening it exposes. For this add-on that matters —
    # one of them is the raw microphone feed.
    ports = set(cfg.get("ports") or {})
    assert ports - set(cfg.get("ports_description") or {}) == set(), (
        "ports with no ports_description"
    )


def test_the_dashboard_serves_its_own_recordings():
    """Under Ingress the page is loaded from Home Assistant's origin, and the
    add-on publishes no port for the WAV server — so handing the browser the
    audio_url from the payload (http://127.0.0.1:9090/...) plays nothing at
    all. Playback has to go back through this app, on the path the page came
    from."""
    dashboard = (REPO / "VoiceBM/bin/voicebm_dashboard.py").read_text(encoding="utf-8")
    assert "@app.route('/audio/<path:relpath>')" in dashboard
    assert "new Audio(window.vbPath('/audio' + path))" in dashboard
    assert "new Audio(url)" not in dashboard


# ── the s6 service tree ─────────────────────────────────────────────────────

def _service_dirs():
    return sorted(p for p in S6.iterdir() if p.is_dir() and p.name != "user")


def test_every_service_is_actually_enabled():
    """A service directory that is not listed in user/contents.d is inert: s6
    never starts it, and nothing anywhere reports that."""
    enabled = {p.name for p in (S6 / "user/contents.d").iterdir()}
    defined = {p.name for p in _service_dirs()}
    assert defined == enabled, f"defined but not enabled: {defined - enabled}"


def test_every_service_declares_a_type_and_a_run_script():
    for service in _service_dirs():
        kind = (service / "type").read_text(encoding="utf-8").strip()
        assert kind in ("longrun", "oneshot"), f"{service.name}: type={kind!r}"
        run = service / "run"
        assert run.is_file(), f"{service.name} has no run script"
        first_line = run.read_text(encoding="utf-8").splitlines()[0]
        assert first_line.startswith("#!/command/with-contenv"), (
            f"{service.name}: run must use with-contenv, or it cannot see the "
            f"MQTT credentials init-voicebm resolved"
        )
        if kind == "oneshot":
            # s6-rc runs a oneshot's `up` file, not its `run` script directly.
            assert (service / "up").read_text(encoding="utf-8").strip().endswith("/run")


def test_every_role_waits_for_init_and_init_waits_for_base():
    for service in _service_dirs():
        deps = {p.name for p in (service / "dependencies.d").iterdir()}
        if service.name == "init-voicebm":
            assert deps == {"base"}
        else:
            assert "init-voicebm" in deps, (
                f"{service.name} could start before the broker credentials exist"
            )


def test_nothing_in_either_addon_carries_windows_line_endings():
    r"""This repository is authored on Windows. A CRLF run script fails with
    "/usr/bin/env: 'bash\r': No such file or directory" — an error that points
    at the interpreter rather than at the line endings, and one that an editor
    or a careless rewrite will happily reintroduce.

    The sweep covers BOTH add-on directories and every text file, not just the
    shell scripts under the main one. That is deliberate: this bug actually
    happened, in the ASR add-on's run.sh, which a narrower check had excluded."""
    text_suffixes = {".sh", ".yaml", ".yml", ".json", ".md", ".py", ""}
    suspects = [
        path
        for config_path in ADDONS
        for path in config_path.parent.rglob("*")
        if path.is_file() and path.suffix in text_suffixes
    ]
    assert suspects
    for path in suspects:
        assert b"\r\n" not in path.read_bytes(), f"{path} has CRLF line endings"
