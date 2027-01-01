"""
Behaviour of the plugin's environment scripts (scripts/plugin/*.sh) that can be
checked without pixi or CASA: the platform guard and build-log handling.

The full build path (real pixi, real casatools) is exercised in CI by
scripts/ci/plugin_env_smoke.sh.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts" / "plugin"

# pixi platform name -> `uname -s`-`uname -m`
_PIXI_TO_UNAME = {
    "linux-64": "Linux-x86_64",
    "linux-aarch64": "Linux-aarch64",
    "osx-64": "Darwin-x86_64",
    "osx-arm64": "Darwin-arm64",
}


def _supported_platforms() -> list[str]:
    text = (SCRIPTS / "env-lib.sh").read_text()
    m = re.search(r"^RA_SUPPORTED_PLATFORMS=\(([^)]*)\)", text, re.M)
    assert m, "RA_SUPPORTED_PLATFORMS not found in env-lib.sh"
    return m.group(1).split()


def test_supported_platforms_match_pixi_toml():
    pixi = tomllib.loads((REPO_ROOT / "pixi.toml").read_text())
    expected = sorted(_PIXI_TO_UNAME[p] for p in pixi["workspace"]["platforms"])
    assert sorted(_supported_platforms()) == expected


@pytest.fixture
def unsupported_machine(tmp_path: Path) -> dict[str, str]:
    """Env for running the scripts as if on Linux/aarch64, with a fresh data dir."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uname = fake_bin / "uname"
    uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Linux ;; -m) echo aarch64 ;; esac\n')
    uname.chmod(0o755)
    data = tmp_path / "plugin-data"
    return dict(
        os.environ,
        PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        CLAUDE_PLUGIN_DATA=str(data),
    )


def test_hook_on_unsupported_platform_explains_and_builds_nothing(unsupported_machine):
    out = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--hook"],
        env=unsupported_machine,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    msg = json.loads(out)
    assert "Linux-aarch64" in msg["systemMessage"]
    assert "cannot run" in msg["hookSpecificOutput"]["additionalContext"]
    data = Path(unsupported_machine["CLAUDE_PLUGIN_DATA"])
    assert not (data / "build.log").exists() and not (data / "build.flock").exists()


def test_launcher_on_unsupported_platform_fails_fast(unsupported_machine):
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "serve.sh")],
        env=unsupported_machine,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 1
    assert proc.stdout == ""  # stdout is the JSON-RPC stream
    assert "this machine is Linux-aarch64" in proc.stderr
    assert not Path(unsupported_machine["CLAUDE_PLUGIN_DATA"], "build.flock").exists()


@pytest.fixture
def no_pixi(tmp_path: Path) -> dict[str, str]:
    """Env whose PATH has no pixi or uv, fresh data dir. A PATH folder holding either is
    replaced by links to its other programs, since bash can live in the same folder."""
    path = []
    for i, d in enumerate(os.environ["PATH"].split(os.pathsep)):
        if not any(os.access(Path(d, tool), os.X_OK) for tool in ("pixi", "uv")):
            path.append(d)
            continue
        farm = tmp_path / f"path-{i}"
        farm.mkdir()
        for f in Path(d).iterdir():
            if f.name not in ("pixi", "uv"):
                (farm / f.name).symlink_to(f)
        path.append(str(farm))
    return dict(
        os.environ, PATH=os.pathsep.join(path), CLAUDE_PLUGIN_DATA=str(tmp_path / "plugin-data")
    )


def test_hook_without_pixi_or_uv_asks_for_one_and_builds_nothing(no_pixi):
    out = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--hook"],
        env=no_pixi,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    msg = json.loads(out)
    assert "neither pixi nor uv is on PATH" in msg["systemMessage"]
    assert "https://pixi.sh" in msg["systemMessage"]
    assert "https://docs.astral.sh/uv/" in msg["systemMessage"]
    assert "install pixi" in msg["hookSpecificOutput"]["additionalContext"]
    assert not Path(no_pixi["CLAUDE_PLUGIN_DATA"], "build.flock").exists()


@pytest.mark.parametrize("plugin", [True, False], ids=["plugin", "clone"])
def test_launcher_without_pixi_fails_loudly(no_pixi, plugin):
    env = no_pixi if plugin else {k: v for k, v in no_pixi.items() if k != "CLAUDE_PLUGIN_DATA"}
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "serve.sh")],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 1
    assert proc.stdout == ""  # stdout is the JSON-RPC stream
    if plugin:
        assert "Neither pixi" in proc.stderr and "uv" in proc.stderr
    else:  # a clone runs from the repo's own pixi environment
        assert "pixi is not on PATH" in proc.stderr
    assert not Path(no_pixi["CLAUDE_PLUGIN_DATA"], "build.flock").exists()


def _ra_source_hash(env: dict[str, str]) -> str:
    return subprocess.run(
        ["bash", "-c", f'source "{SCRIPTS / "env-lib.sh"}" && ra_source_hash'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_build_starts_a_fresh_log_and_keeps_the_previous_one(tmp_path: Path):
    # A ready environment (stamp == source hash, server executable present)
    # makes --build stop at "already up to date", after the log rotation and
    # before any pixi call, so this runs without pixi.
    data = tmp_path / "plugin-data"
    prefix = tmp_path / "env"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "ms-inspect").write_text("#!/bin/sh\n")
    (prefix / "bin" / "ms-inspect").chmod(0o755)
    data.mkdir()
    env = dict(os.environ, CLAUDE_PLUGIN_DATA=str(data))
    (data / "env.prefix").write_text(f"{prefix}\n")
    (data / "env.stamp").write_text(_ra_source_hash(env) + "\n")
    (data / "build.log").write_text("=== old build\nold output\n")

    with (data / "build.log").open("a") as log_out:  # as ra_spawn_build does
        subprocess.run(
            ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"],
            env=env,
            stdout=log_out,
            stderr=subprocess.STDOUT,
            check=True,
        )

    assert (data / "build.log.prev").read_text() == "=== old build\nold output\n"
    log = (data / "build.log").read_text()
    assert "old output" not in log
    assert log.startswith("=== [") and "environment already up to date" in log


# --- build lock, readiness stamp, launcher --------------------------------


def _lib(snippet: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a bash snippet with env-lib.sh sourced."""
    return subprocess.run(
        ["bash", "-c", f'source "{SCRIPTS / "env-lib.sh"}"\n{snippet}'],
        env=env,
        capture_output=True,
        text=True,
    )


def _fake_bin(tmp_path: Path, **scripts: str) -> Path:
    """A directory of executable shell scripts, to put first on PATH."""
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    return bin_dir


@pytest.fixture
def plugin_env(tmp_path: Path) -> dict[str, str]:
    data = tmp_path / "plugin-data"
    data.mkdir()
    return dict(os.environ, CLAUDE_PLUGIN_DATA=str(data))


def _data(env: dict[str, str]) -> Path:
    return Path(env["CLAUDE_PLUGIN_DATA"])


@contextlib.contextmanager
def _held_lock(env: dict[str, str]):
    """Hold the build lock from this process, as a running build would."""
    with (_data(env) / "build.flock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def test_build_running_follows_the_lock(plugin_env):
    with _held_lock(plugin_env):
        assert _lib("ra_build_running", plugin_env).returncode == 0
    assert _lib("ra_build_running", plugin_env).returncode == 1


def test_second_build_waits_for_the_lock(tmp_path, plugin_env):
    installs = tmp_path / "installs"
    fake = _fake_bin(tmp_path, pixi=f'echo run >>"{installs}"; exit 1')
    env = dict(plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}")
    with _held_lock(env):
        build = subprocess.Popen(
            ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1)
        assert build.poll() is None
        assert not installs.exists()
    build.wait(timeout=60)
    assert installs.read_text().split() == ["run"]


def test_lock_of_a_killed_holder_is_free(plugin_env):
    holder = subprocess.Popen(
        [
            "bash",
            "-c",
            f'source "{SCRIPTS / "env-lib.sh"}"; exec 9>>"$RA_LOCK"; ra_lock 9; '
            "echo locked; exec sleep 60",
        ],
        env=plugin_env,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout.readline().strip() == "locked"
    assert _lib("ra_build_running", plugin_env).returncode == 0
    holder.kill()
    holder.wait(timeout=10)
    assert _lib("ra_build_running", plugin_env).returncode == 1


def _fake_build_tools(tmp_path: Path, casatools_ok: bool) -> Path:
    """Fake pixi whose environment prefix has a python that can or cannot import casatools."""
    prefix = tmp_path / "env"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "ms-inspect").write_text("#!/bin/sh\n")
    (prefix / "bin" / "ms-inspect").chmod(0o755)
    (prefix / "bin" / "python").write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >>"{prefix}/python.log"\n'
        f"exit {0 if casatools_ok else 1}\n"
    )
    (prefix / "bin" / "python").chmod(0o755)
    return _fake_bin(tmp_path, pixi=f'case "$1" in install) exit 0 ;; run) echo "{prefix}" ;; esac')


def _build(tmp_path: Path, env: dict[str, str], casatools_ok: bool):
    fake = _fake_build_tools(tmp_path, casatools_ok)
    env = dict(env, PATH=f"{fake}{os.pathsep}{env['PATH']}", HOME=str(tmp_path / "home"))
    return subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True, text=True
    )


def test_build_writes_prefix_and_stamp(tmp_path, plugin_env):
    proc = _build(tmp_path, plugin_env, casatools_ok=True)
    assert proc.returncode == 0, proc.stderr
    data = _data(plugin_env)
    assert (data / "env.stamp").read_text().strip() == _ra_source_hash(plugin_env)
    assert (data / "env.prefix").read_text().strip() == str(tmp_path / "env")
    assert not list(data.glob("*.tmp"))
    assert _lib("ra_ready", plugin_env).returncode == 0


def test_build_without_casatools_fails_and_writes_no_stamp(tmp_path, plugin_env):
    proc = _build(tmp_path, plugin_env, casatools_ok=False)
    assert proc.returncode != 0
    assert "CASA 6.7.6.14 still not installed" in proc.stderr
    assert not (_data(plugin_env) / "env.stamp").exists()


def test_build_without_server_packages_fails_and_writes_no_stamp(tmp_path, plugin_env):
    fake = _fake_build_tools(tmp_path, casatools_ok=True)
    python = tmp_path / "env" / "bin" / "python"
    python.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >>"{tmp_path}/env/python.log"\n'
        'case "$*" in *ms_create*) exit 1 ;; esac\nexit 0\n'
    )
    env = dict(
        plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}", HOME=str(tmp_path / "home")
    )
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True, text=True
    )
    assert proc.returncode != 0
    assert "ms_create do not import; build failed" in proc.stderr
    assert not (_data(plugin_env) / "env.stamp").exists()


def test_build_without_pixi_uses_uv_and_the_pinned_requirements(tmp_path, no_pixi):
    data = Path(no_pixi["CLAUDE_PLUGIN_DATA"])
    data.mkdir()
    venv = data / "app" / ".venv"
    calls = tmp_path / "uv.log"
    # Fake uv: `uv venv ... PREFIX` makes PREFIX with a python that passes every check.
    fake = _fake_bin(
        tmp_path,
        uv=f'''printf '%s\\n' "$*" >>"{calls}"
if [ "$1" = venv ]; then
    for a; do last="$a"; done
    mkdir -p "$last/bin"
    printf '#!/bin/sh\\nexit 0\\n' >"$last/bin/python"
    printf '#!/bin/sh\\n' >"$last/bin/ms-inspect"
    chmod +x "$last/bin/python" "$last/bin/ms-inspect"
fi''',
    )
    env = dict(no_pixi, PATH=f"{fake}{os.pathsep}{no_pixi['PATH']}", HOME=str(tmp_path / "home"))
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr + (data / "build.log").read_text()
    log = calls.read_text().splitlines()
    assert log[0] == f"venv --python 3.12 --seed --allow-existing {venv}"
    assert f"-r {data / 'app' / 'requirements-uv.txt'}" in log[1]
    assert log[2].endswith(f"--no-deps -e {data / 'app'}")
    assert (data / "app" / "requirements-uv.txt").exists()
    assert (data / "env.prefix").read_text().strip() == str(venv)
    assert _lib("ra_ready", env).returncode == 0


def _locked_version(lock: str, name: str) -> set[str]:
    """Versions of `name` in pixi.lock's linux-64 entries (conda package or PyPI wheel)."""
    n = re.escape(name)
    conda = re.findall(rf"/(?:linux-64|noarch)/{n}-([0-9][^-/\s]*)-", lock)
    wheel = re.findall(rf"/{n}-([0-9][^-/\s]*)-[^/\s]*(?:manylinux|none-any)[^/\s]*\.whl", lock)
    return set(conda + wheel)


@pytest.mark.parametrize(
    ("name", "conda_name"),
    [
        ("casatools", "casatools"),
        ("casatasks", "casatasks"),
        ("bdsf", "bdsf"),
        ("numpy", "numpy"),
        ("scipy", "scipy"),
        ("astropy", "astropy"),
        ("bokeh", "bokeh"),
        ("matplotlib", "matplotlib-base"),
        ("mcp", "mcp"),
        ("pydantic", "pydantic"),
    ],
)
def test_requirements_uv_pins_match_pixi_lock(name, conda_name):
    """requirements-uv.txt (the no-pixi build) installs what pixi.lock pins; regenerate with
    `pixi run lock-uv`."""
    reqs = (REPO_ROOT / "requirements-uv.txt").read_text()
    n = re.escape(name)
    pinned = set(re.findall(rf"^{n}==([^\s;]+)", reqs, re.M))
    pinned |= set(re.findall(rf"^{n} @ \S+/{n}-([0-9][^-/\s]*)-", reqs, re.M))
    locked = _locked_version((REPO_ROOT / "pixi.lock").read_text(), conda_name)
    assert len(pinned) == 1, f"requirements-uv.txt pins {name} {pinned}"
    assert pinned <= locked, f"requirements-uv.txt {name} {pinned}, pixi.lock {locked}"


def test_requirements_uv_linux_casatools_is_the_manylinux_2_28_wheel():
    """The manylinux_2_34 wheel needs system OpenSSL >= 3.2 (fails on Ubuntu 24.04); the
    2_28 wheel bundles its own. See uv-overrides.txt."""
    reqs = (REPO_ROOT / "requirements-uv.txt").read_text()
    linux = [line for line in reqs.splitlines() if line.startswith("casatools") and "linux" in line]
    assert len(linux) == 1, linux
    assert "manylinux_2_28_x86_64.whl#sha256=" in linux[0], linux[0]


def _fake_casa_site(tmp_path: Path, tools: str | None, tasks: str | None) -> Path:
    """A site directory with importable stub casaconfig/casatools/casatasks and the given versions."""
    site = tmp_path / f"site-{tools}-{tasks}"
    (site / "casaconfig").mkdir(parents=True)
    (site / "casaconfig" / "__init__.py").write_text("class config:\n    logfile = None\n")
    (site / "casatools").mkdir()
    (site / "casatools" / "__init__.py").write_text("")
    (site / "casatasks").mkdir()
    (site / "casatasks" / "__init__.py").write_text("")
    for name, version in (("casatools", tools), ("casatasks", tasks)):
        if version is None:
            continue
        dist = site / f"{name}-{version}.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    return site


@pytest.mark.parametrize(
    ("tools", "tasks", "rc"),
    [
        ("PIN", "PIN", 0),
        ("6.7.0.31", "PIN", 1),
        ("PIN", "6.7.0.31", 1),
        ("6.7.0.31", "6.7.0.31", 1),
    ],
)
def test_ra_casa_check_compares_both_versions(tmp_path, plugin_env, tools, tasks, rc):
    import sys

    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    site = _fake_casa_site(tmp_path, tools.replace("PIN", pin), tasks.replace("PIN", pin))
    env = dict(plugin_env, PYTHONPATH=str(site))
    assert _lib(f'ra_casa_check "{sys.executable}"', env).returncode == rc


def test_build_checks_and_installs_the_pinned_casa_version(tmp_path, plugin_env):
    from ms_inspect.util.task_spec import schema_version

    _build(tmp_path, plugin_env, casatools_ok=False)
    calls = (tmp_path / "env" / "python.log").read_text()
    pin = schema_version()
    # The check compares versions, so a reused environment with another CASA is reinstalled.
    assert f"== '{pin}'" in calls
    assert f"-m pip install casatools=={pin} casatasks=={pin} --quiet" in calls


@pytest.mark.parametrize(
    ("tools", "tasks", "rc"),
    [
        ("PIN", "PIN", 0),
        ("6.7.0.31", "PIN", 1),
        ("PIN", "6.7.0.31", 1),
        ("6.7.0.31", "6.7.0.31", 1),
        (None, "PIN", 1),
        ("PIN", None, 1),
    ],
)
def test_ra_casa_installed_checks_versions_without_importing_casatools(
    tmp_path, plugin_env, tools, tasks, rc
):
    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    site = _fake_casa_site(
        tmp_path,
        None if tools is None else tools.replace("PIN", pin),
        None if tasks is None else tasks.replace("PIN", pin),
    )
    for pkg in ("casatools", "casatasks", "casaconfig"):
        (site / pkg / "__init__.py").write_text(
            'raise RuntimeError("RemoteError: must not import")\n'
        )
    venv = _bare_python(tmp_path)
    env = dict(plugin_env, PYTHONPATH=str(site))
    proc = _lib(f'ra_casa_installed "{venv}/bin/python"', env)
    assert proc.returncode == rc
    assert proc.stdout == ""
    if rc == 0:
        assert proc.stderr == ""
    else:
        assert f"CASA {pin}" in proc.stderr


@pytest.mark.parametrize(
    ("defect", "expected_pkg"),
    [
        ("missing_casaconfig", "casaconfig"),
        ("namespace_casatools", "casatools"),
        ("namespace_casatasks", "casatasks"),
        ("namespace_casaconfig", "casaconfig"),
    ],
)
def test_ra_casa_installed_rejects_missing_and_namespace_packages(
    tmp_path, plugin_env, defect, expected_pkg
):
    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    site = _fake_casa_site(tmp_path, pin, pin)
    if defect == "missing_casaconfig":
        shutil.rmtree(site / "casaconfig")
    else:
        (site / expected_pkg / "__init__.py").unlink()
    venv = _bare_python(tmp_path)
    env = dict(plugin_env, PYTHONPATH=str(site))
    proc = _lib(f'ra_casa_installed "{venv}/bin/python"', env)
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert expected_pkg in proc.stderr


@pytest.mark.parametrize("fail", [False, True], ids=["ok", "fail"])
def test_ra_casa_check_redirects_stdout_to_stderr(tmp_path, plugin_env, fail):
    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    site = _fake_casa_site(tmp_path, pin, pin)
    body = 'print("measures data is not available")\n'
    if fail:
        body += 'raise RuntimeError("RemoteError")\n'
    (site / "casatools" / "__init__.py").write_text(body)
    venv = _bare_python(tmp_path)
    env = dict(plugin_env, PYTHONPATH=str(site))
    proc = _lib(f'ra_casa_check "{venv}/bin/python"', env)
    assert proc.returncode == (1 if fail else 0)
    assert proc.stdout == ""
    assert "measures data is not available" in proc.stderr
    if fail:
        assert "RemoteError" in proc.stderr


def test_build_does_not_retry_pip_when_casa_installed_but_import_fails(tmp_path, plugin_env):
    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    fake = _fake_build_tools(tmp_path, casatools_ok=True)
    python = tmp_path / "env" / "bin" / "python"
    python.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >>"{tmp_path}/env/python.log"\n'
        'case "$*" in\n'
        '    *"import sys, casatools"*)\n'
        '        echo "measures data is not available"\n'
        '        echo "RemoteError: measures update failed" >&2\n'
        "        exit 1\n"
        "        ;;\n"
        "esac\n"
        "exit 0\n"
    )
    env = dict(
        plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}", HOME=str(tmp_path / "home")
    )
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True, text=True
    )
    assert proc.returncode != 0
    calls = (tmp_path / "env" / "python.log").read_text()
    assert "-m pip install" not in calls
    assert calls.count("import sys, casatools") == 1
    assert "measures data is not available" in proc.stderr
    assert "RemoteError: measures update failed" in proc.stderr
    assert "measures data is not available" not in proc.stdout
    assert "RemoteError: measures update failed" not in proc.stdout
    assert (
        f"CASA {pin} is installed but failed to import (see output above); build failed"
        in proc.stderr
    )
    assert not (_data(plugin_env) / "env.stamp").exists()


@pytest.mark.parametrize("casa_installed", [True, False], ids=["casa-present", "casa-missing"])
def test_launcher_clone_path_checks_casa_without_importing_and_keeps_stdout_clean(
    tmp_path, casa_installed
):
    from ms_inspect.util.task_spec import schema_version

    pin = schema_version()
    calls_log = tmp_path / "pixi.log"
    casa_rc = 0 if casa_installed else 1
    fake = _fake_bin(
        tmp_path,
        pixi=f'''printf '%s\\n' "$*" >>"{calls_log}"
case "$1" in
    install)
        echo "pixi install stdout chatter"
        exit 0
        ;;
    run)
        case "$*" in
            *find_spec*)
                echo "casa installed stdout chatter"
                exit {casa_rc}
                ;;
            *"-m pip install"*)
                echo "pip install stdout chatter"
                exit 0
                ;;
            *bdsf*)
                echo "bdsf check stdout chatter"
                exit 0
                ;;
            *" serve")
                printf '{{"jsonrpc":"2.0","result":"ready"}}\\n'
                exit 0
                ;;
            *)
                echo "unexpected pixi run: $*" >&2
                exit 99
                ;;
        esac
        ;;
    *)
        echo "unexpected pixi call: $*" >&2
        exit 99
        ;;
esac''',
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("CLAUDE_PLUGIN_DATA", "CLAUDE_PLUGIN_ROOT", "HOME")
    }
    env["PATH"] = f"{fake}{os.pathsep}{env['PATH']}"
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "launch.sh"), "ms-inspect", "serve"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == '{"jsonrpc":"2.0","result":"ready"}\n'
    assert "pixi install stdout chatter" in proc.stderr
    calls = calls_log.read_text()
    assert "find_spec" in calls
    assert "import sys, casatools" not in calls
    if casa_installed:
        assert "-m pip install" not in calls
    else:
        assert f"-m pip install casatools=={pin} casatasks=={pin} --quiet" in calls
        assert "pip install stdout chatter" in proc.stderr


def _bdsf_pin() -> str:
    m = re.search(r"^RA_BDSF_VERSION=(\S+)$", (SCRIPTS / "env-lib.sh").read_text(), re.M)
    assert m, "RA_BDSF_VERSION not found in env-lib.sh"
    return m.group(1)


def test_bdsf_pin_matches_lock_and_every_pip_pin():
    pin = _bdsf_pin()
    lock = (REPO_ROOT / "pixi.lock").read_text()
    locked = set(re.findall(r"/bdsf-([0-9.]+)-[^/\s]*manylinux[^/\s]*\.whl", lock))
    assert locked == {pin}, f"pixi.lock linux-64 bdsf {locked} != RA_BDSF_VERSION {pin}"
    assert "/bdsf-" not in "".join(re.findall(r"\S+\.tar\.gz", lock)), "pixi.lock has a bdsf sdist"
    for rel in (
        ".github/workflows/ci.yml",
        "README.md",
        "pyproject.toml",
        "src/ms_modify/make_mask.py",
    ):
        pins = set(re.findall(r"bdsf==([0-9][0-9.]*[0-9])", (REPO_ROOT / rel).read_text()))
        assert pins == {pin}, f"{rel} pins bdsf {pins}, RA_BDSF_VERSION is {pin}"


def _bare_python(tmp_path: Path) -> Path:
    """A real interpreter whose environment has no third-party packages."""
    import sys

    venv = tmp_path / "bare-env"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    return venv


@pytest.mark.parametrize(
    ("version", "module", "rc"),
    [("PIN", True, 0), ("1.13.0", True, 1), ("PIN", False, 1), (None, False, 1)],
)
def test_ra_bdsf_check_imports_and_compares_the_version(tmp_path, plugin_env, version, module, rc):
    venv = _bare_python(tmp_path)
    site = tmp_path / "site-bdsf"
    site.mkdir()
    if version is not None:
        version = version.replace("PIN", _bdsf_pin())
        dist = site / f"bdsf-{version}.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: bdsf\nVersion: {version}\n")
    if module:
        (site / "bdsf").mkdir()
        (site / "bdsf" / "__init__.py").write_text("")
    env = dict(plugin_env, PYTHONPATH=str(site))
    assert _lib(f'ra_bdsf_check "{venv}/bin/python"', env).returncode == rc


def test_build_without_bdsf_warns_and_still_succeeds(tmp_path, plugin_env):
    # CASA is present; the bdsf check and the bdsf pip install both fail.
    fake = _fake_build_tools(tmp_path, casatools_ok=True)
    (tmp_path / "env" / "bin" / "python").write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >>"{tmp_path}/env/python.log"\n'
        'case "$*" in *bdsf*) exit 1 ;; esac\nexit 0\n'
    )
    env = dict(
        plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}", HOME=str(tmp_path / "home")
    )
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
    assert "ms_make_mask is unavailable" in proc.stdout + proc.stderr
    calls = (tmp_path / "env" / "python.log").read_text()
    assert f"-m pip install bdsf=={_bdsf_pin()} --only-binary=:all: --quiet" in calls
    assert (_data(plugin_env) / "env.stamp").exists()


_HOOK_MODULES = {"audit_hook.sh": "audit_hook", "session_end.sh": "accounting"}


def _run_hook(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPTS / script)], input="{}", env=env, capture_output=True, text=True
    )


@pytest.mark.parametrize("script", sorted(_HOOK_MODULES))
def test_hook_skips_quietly_when_env_lacks_ms_create(tmp_path, plugin_env, script):
    venv = _bare_python(tmp_path)
    (_data(plugin_env) / "env.prefix").write_text(f"{venv}\n")
    proc = _run_hook(script, plugin_env)
    assert proc.returncode == 0
    # Skipped, but not silently: one line on stderr names the cause.
    assert "ms_create is not importable" in proc.stderr


@pytest.mark.parametrize("script", sorted(_HOOK_MODULES))
def test_hook_runs_its_module_when_env_has_ms_create(tmp_path, plugin_env, script):
    # A stub ms_create on the environment's site path (a .pth, as an editable
    # install adds it): the guard must pass and the hook must run the module.
    venv = _bare_python(tmp_path)
    stub = tmp_path / "stub-src"
    (stub / "ms_create").mkdir(parents=True)
    (stub / "ms_create" / "__init__.py").write_text("")
    marker = tmp_path / "ran"
    (stub / "ms_create" / f"{_HOOK_MODULES[script]}.py").write_text(
        f"open({str(marker)!r}, 'w').close()\n"
    )
    (next(venv.glob("lib/python*/site-packages")) / "stub.pth").write_text(f"{stub}\n")
    (_data(plugin_env) / "env.prefix").write_text(f"{venv}\n")
    proc = _run_hook(script, plugin_env)
    assert proc.returncode == 0, proc.stderr
    assert marker.exists()


def test_failed_rebuild_leaves_no_stale_stamp(tmp_path, plugin_env):
    # An environment built from other sources, then a rebuild whose pixi
    # install fails after app/ has been changed.
    data = _data(plugin_env)
    prefix = tmp_path / "old-env"
    (prefix / "bin").mkdir(parents=True)
    (data / "env.prefix").write_text(f"{prefix}\n")
    (data / "env.stamp").write_text("hash-of-older-sources\n")
    fake = _fake_bin(tmp_path, pixi="exit 1")
    env = dict(plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}")
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "ensure-env.sh"), "--build"], env=env, capture_output=True
    )
    assert proc.returncode != 0
    assert not (data / "env.stamp").exists()


def test_launcher_serves_a_build_that_finishes_during_the_wait(tmp_path, plugin_env):
    # The build finishes between the wait loop's readiness check and its lock
    # check. Fake flock: its first call reports the lock held; its second call
    # writes a ready environment and reports the lock free.
    data = _data(plugin_env)
    prefix = tmp_path / "env"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "ms-inspect").write_text("#!/bin/sh\necho served >&2\n")
    (prefix / "bin" / "ms-inspect").chmod(0o755)
    stamp_src = tmp_path / "stamp"
    stamp_src.write_text(_ra_source_hash(plugin_env) + "\n")
    calls = tmp_path / "flock-calls"
    fake = _fake_bin(
        tmp_path,
        pixi="exit 0",
        flock=(
            f'echo x >>"{calls}"\n'
            f'if [ "$(wc -l <"{calls}")" -eq 1 ]; then exit 1; fi\n'
            f'echo "{prefix}" >"{data}/env.prefix"; cp "{stamp_src}" "{data}/env.stamp"'
        ),
    )
    env = dict(plugin_env, PATH=f"{fake}{os.pathsep}{plugin_env['PATH']}", RADIO_MCP_ENV_WAIT="1")
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "serve.sh")],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "served" in proc.stderr, proc.stderr
    assert "build failed" not in proc.stderr


# --- run-step.sh validation, isolation, and timeouts ----------------------


def test_run_step_rejects_invalid_python_exe_before_backgrounding(tmp_path: Path):
    script = tmp_path / "step.py"
    script.write_text("print('should not run')\n")

    non_exec = tmp_path / "not_executable"
    non_exec.write_text("#!/bin/sh\necho nope\n")
    non_exec.chmod(0o644)

    a_dir = tmp_path / "dir_not_python"
    a_dir.mkdir()

    bad_candidates = [
        "",
        str(tmp_path / "missing_python"),
        str(non_exec),
        str(a_dir),
        "definitely_missing_python_cmd_xyz",
        "eval",  # shell builtin, not an executable file on PATH
    ]
    for bad_py in bad_candidates:
        proc = subprocess.run(
            ["bash", str(SCRIPTS / "run-step.sh"), bad_py, str(script), "--wait", "2"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 2, (
            f"bad_py={bad_py!r}: rc={proc.returncode}, out={proc.stdout!r}, err={proc.stderr!r}"
        )
        assert "status=error" in proc.stderr, f"bad_py={bad_py!r}: err={proc.stderr!r}"
        assert not (tmp_path / "step.py.pid").exists()
        assert not (tmp_path / "step.py.log").exists()
        assert not (tmp_path / "step.py.rc").exists()


def test_run_step_rejects_invalid_option_values_and_env(tmp_path: Path):
    import sys

    script = tmp_path / "step.py"
    script.write_text("print('ok')\n")

    bad_cli_args = [
        ["--wait"],
        ["--wait", "abc"],
        ["--interval", "0"],
        ["--interval", "0.0"],
        ["--interval", "-1"],
        ["--max-wall-s", "-5"],
        ["--stall-s", "nope"],
        ["--bogus-flag"],
    ]
    for extra in bad_cli_args:
        proc = subprocess.run(
            ["bash", str(SCRIPTS / "run-step.sh"), sys.executable, str(script), *extra],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 2, f"extra={extra}: rc={proc.returncode}, err={proc.stderr!r}"
        assert "status=error" in proc.stderr

    for env_var in ("RA_RUN_STEP_MAX_WALL_S", "RA_RUN_STEP_STALL_S"):
        env = dict(os.environ, **{env_var: "bad"})
        proc = subprocess.run(
            ["bash", str(SCRIPTS / "run-step.sh"), sys.executable, str(script), "--wait", "2"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 2, f"{env_var}: rc={proc.returncode}, err={proc.stderr!r}"
        assert "status=error" in proc.stderr


def test_run_step_max_wall_s_kills_process_group_and_trapping_grandchild(tmp_path: Path):
    import sys

    gc_pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "noisy_with_grandchild.py"
    script.write_text(
        f"import subprocess, sys, time\n"
        f"from pathlib import Path\n"
        f"gc = subprocess.Popen([\n"
        f"    sys.executable, '-c',\n"
        f"    'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)',\n"
        f"])\n"
        f"Path({str(gc_pid_file)!r}).write_text(str(gc.pid))\n"
        f"for i in range(200):\n"
        f"    print(f'tick {{i}}', flush=True)\n"
        f"    time.sleep(0.15)\n"
    )

    proc = subprocess.run(
        [
            "bash",
            str(SCRIPTS / "run-step.sh"),
            sys.executable,
            str(script),
            "--wait",
            "15",
            "--interval",
            "0.2",
            "--max-wall-s",
            "2",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 124, proc.stdout + proc.stderr
    assert "status=timeout" in proc.stdout
    assert "max_wall_s=2" in proc.stdout
    assert not (tmp_path / "noisy_with_grandchild.py.pid").exists()
    assert not (tmp_path / "noisy_with_grandchild.py.rc").exists()

    assert gc_pid_file.is_file()
    gc_pid = int(gc_pid_file.read_text().strip())
    # Grandchild trapped SIGTERM, so it must have been killed via SIGKILL to the process group.
    with pytest.raises(ProcessLookupError):
        os.kill(gc_pid, 0)


def test_run_step_max_wall_s_env_var(tmp_path: Path):
    import sys

    script = tmp_path / "env_timeout.py"
    script.write_text(
        "import time\n"
        "for i in range(100):\n"
        "    print(f'work {i}', flush=True)\n"
        "    time.sleep(0.2)\n"
    )
    env = dict(os.environ, RA_RUN_STEP_MAX_WALL_S="2")
    proc = subprocess.run(
        [
            "bash",
            str(SCRIPTS / "run-step.sh"),
            sys.executable,
            str(script),
            "--wait",
            "15",
            "--interval",
            "0.2",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 124, proc.stdout + proc.stderr
    assert "status=timeout" in proc.stdout
    assert not (tmp_path / "env_timeout.py.pid").exists()


def test_run_step_stall_s_kills_silent_script_and_allows_active_script(tmp_path: Path):
    import sys

    silent_script = tmp_path / "silent_hang.py"
    silent_script.write_text("import time\nprint('starting', flush=True)\ntime.sleep(60)\n")
    proc_silent = subprocess.run(
        [
            "bash",
            str(SCRIPTS / "run-step.sh"),
            sys.executable,
            str(silent_script),
            "--wait",
            "15",
            "--interval",
            "0.2",
            "--stall-s",
            "2",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_silent.returncode == 124, proc_silent.stdout + proc_silent.stderr
    assert "status=stalled" in proc_silent.stdout
    assert "max_stall_s=2" in proc_silent.stdout
    assert not (tmp_path / "silent_hang.py.pid").exists()

    active_script = tmp_path / "active_work.py"
    active_script.write_text(
        "import time\n"
        "for i in range(8):\n"
        "    print(f'progress {i}', flush=True)\n"
        "    time.sleep(0.35)\n"
        "print('all done', flush=True)\n"
    )
    env = dict(os.environ, RA_RUN_STEP_STALL_S="2")
    proc_active = subprocess.run(
        [
            "bash",
            str(SCRIPTS / "run-step.sh"),
            sys.executable,
            str(active_script),
            "--wait",
            "15",
            "--interval",
            "0.2",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_active.returncode == 0, proc_active.stdout + proc_active.stderr
    assert "status=done rc=0" in proc_active.stdout
    assert "all done" in proc_active.stdout


def test_run_step_preserves_pythonpath_and_insulates_setsid_bootstrapper(tmp_path: Path):
    import sys

    site = tmp_path / "extra_site"
    site.mkdir()
    (site / "ra_test_site_mod.py").write_text("MARKER = 'loaded_from_pythonpath'\n")

    # Hostile os.py in caller CWD must not break the -I setsid bootstrapper on macOS.
    hostile_cwd = tmp_path / "hostile_cwd"
    hostile_cwd.mkdir()
    (hostile_cwd / "os.py").write_text("raise RuntimeError('cwd os.py should not be imported')\n")

    work = tmp_path / "work"
    work.mkdir()
    script = work / "uses_pythonpath.py"
    script.write_text("import ra_test_site_mod\nprint(ra_test_site_mod.MARKER, flush=True)\n")

    env = dict(os.environ, PYTHONPATH=str(site))
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "run-step.sh"), sys.executable, str(script), "--wait", "10"],
        cwd=str(hostile_cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "status=done rc=0" in proc.stdout
    assert "loaded_from_pythonpath" in proc.stdout
