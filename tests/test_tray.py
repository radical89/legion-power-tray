# tests/test_tray.py
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication
import legion_power_tray
from legion_power_tray import (
    Status,
    enter_gaming,
    find_nvidia_pci_address,
    leave_gaming,
    legion_ctl,
    make_icon,
    on_battery,
    read_cpu_limits,
    read_cpu_temp,
    read_fans,
    read_power_draw,
    read_power_state,
    read_refresh_rate,
    read_status,
    status_lines,
    stop_llama,
)


@pytest.fixture(autouse=True)
def _llm_unit(monkeypatch):
    """Tests run with an LLM unit configured; the 'none configured' case patches it back to ''."""
    monkeypatch.setattr(legion_power_tray, "LLM_UNIT", "llama-server.service")


def test_read_power_state_d3cold(tmp_path):
    dev = tmp_path / "0000:02:00.0"
    dev.mkdir()
    (dev / "power_state").write_text("D3cold\n")
    assert read_power_state("0000:02:00.0", sysfs_base=str(tmp_path)) == "D3cold"


def test_read_power_state_d0(tmp_path):
    dev = tmp_path / "0000:02:00.0"
    dev.mkdir()
    (dev / "power_state").write_text("D0\n")
    assert read_power_state("0000:02:00.0", sysfs_base=str(tmp_path)) == "D0"


def test_read_power_state_missing_path(tmp_path):
    assert read_power_state("0000:99:00.0", sysfs_base=str(tmp_path)) == "error"


def test_find_nvidia_pci_address_found(tmp_path):
    dev = tmp_path / "0000:02:00.0"
    dev.mkdir()
    (dev / "vendor").write_text("0x10de\n")
    (dev / "class").write_text("0x030000\n")
    assert find_nvidia_pci_address(sysfs_base=str(tmp_path)) == "0000:02:00.0"


def test_find_nvidia_pci_address_not_found(tmp_path):
    dev = tmp_path / "0000:00:00.0"
    dev.mkdir()
    (dev / "vendor").write_text("0x8086\n")
    (dev / "class").write_text("0x030000\n")
    assert find_nvidia_pci_address(sysfs_base=str(tmp_path)) is None


def test_read_power_draw_returns_float():
    mock = MagicMock()
    mock.stdout = "15.36\n"
    with patch("legion_power_tray.subprocess.run", return_value=mock):
        assert read_power_draw() == pytest.approx(15.36)


def test_read_power_draw_na_returns_none():
    mock = MagicMock()
    mock.stdout = "[N/A]\n"
    with patch("legion_power_tray.subprocess.run", return_value=mock):
        assert read_power_draw() is None


def test_read_power_draw_empty_returns_none():
    mock = MagicMock()
    mock.stdout = "\n"
    with patch("legion_power_tray.subprocess.run", return_value=mock):
        assert read_power_draw() is None


def test_read_power_draw_smi_missing():
    with patch("legion_power_tray.subprocess.run", side_effect=FileNotFoundError):
        assert read_power_draw() is None


def test_read_power_draw_timeout():
    with patch("legion_power_tray.subprocess.run",
               side_effect=subprocess.TimeoutExpired("nvidia-smi", 2)):
        assert read_power_draw() is None


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


def _status(**kw):
    base = dict(profile="balanced", gpu="D3cold", locked=False, battery=False,
                cpu_limits=(65, 90), cpu_temp=50, fans=[2200, 2100, 2900])
    base.update(kw)
    return Status(**base)


def _supply(tmp_path, online):
    d = tmp_path / "supply"
    (d / "ADP0").mkdir(parents=True, exist_ok=True)
    (d / "BAT0").mkdir(exist_ok=True)
    (d / "ADP0" / "type").write_text("Mains\n")
    (d / "ADP0" / "online").write_text(f"{online}\n")
    (d / "BAT0" / "type").write_text("Battery\n")
    return d


def test_on_battery_follows_mains(tmp_path):
    assert on_battery(_supply(tmp_path, 0)) is True
    assert on_battery(_supply(tmp_path, 1)) is False


def test_on_battery_false_without_mains_supply(tmp_path):
    assert on_battery(tmp_path) is False   # desktop / unknown: never act as if unplugged


def test_read_cpu_limits(tmp_path):
    (tmp_path / "constraint_0_power_limit_uw").write_text("90000000\n")
    (tmp_path / "constraint_1_power_limit_uw").write_text("110000000\n")
    assert read_cpu_limits(tmp_path) == (90, 110)
    (tmp_path / "constraint_1_power_limit_uw").write_text("junk\n")
    assert read_cpu_limits(tmp_path) is None


def _hwmon(tmp_path, n, name, files):
    d = tmp_path / f"hwmon{n}"
    d.mkdir()
    (d / "name").write_text(name + "\n")
    for f, v in files.items():
        (d / f).write_text(v + "\n")


def test_read_cpu_temp_and_fans(tmp_path):
    _hwmon(tmp_path, 1, "nvme", {"temp1_input": "40000"})
    _hwmon(tmp_path, 4, "lenovo_wmi_other", {"fan1_input": "2200", "fan2_input": "2100", "fan3_input": "2900"})
    _hwmon(tmp_path, 7, "coretemp", {"temp1_label": "Package id 0", "temp1_input": "58000",
                                     "temp2_label": "Core 0", "temp2_input": "99000"})
    assert read_cpu_temp(tmp_path) == 58
    assert read_fans(tmp_path) == [2200, 2100, 2900]


def test_read_cpu_temp_and_fans_missing(tmp_path):
    assert read_cpu_temp(tmp_path) is None
    assert read_fans(tmp_path) == []


def test_read_status_gaming_needs_lock_and_max_power(tmp_path):
    (tmp_path / "profile").write_text("max-power\n")
    run = tmp_path / "run"
    run.mkdir()
    pci = tmp_path / "pci" / "0000:02:00.0"
    pci.mkdir(parents=True)
    (pci / "power_state").write_text("D0\n")
    kw = dict(profile_file=tmp_path / "profile", state_dir=run, supply_dir=_supply(tmp_path, 1),
              mmio_dir=tmp_path, hwmon_dir=tmp_path, pci_base=str(tmp_path / "pci"))
    st = read_status("0000:02:00.0", **kw)
    assert st.gpu_awake and not st.locked and not st.gaming
    (run / "clocks-locked").write_text("")
    assert read_status("0000:02:00.0", **kw).gaming


def test_status_lines_warn_on_firmware_cap_only_on_ac():
    assert "firmware cap" in "\n".join(status_lines(_status(cpu_limits=(30, 30)), 240.0))
    assert "firmware cap" not in "\n".join(status_lines(_status(cpu_limits=(30, 30), battery=True), None))
    assert "firmware cap" not in "\n".join(status_lines(_status(), None))


def test_status_lines_content():
    text = "\n".join(status_lines(_status(profile="max-power", locked=True, gpu="D0"), 240.0))
    assert "Extreme · Gaming mode · AC" in text
    assert "clocks LOCKED" in text and "awake (D0)" in text and "240 Hz" in text
    assert "fans 2200/2100/2900 rpm" in text


@pytest.mark.parametrize("kw", [
    {}, {"profile": "max-power", "locked": True, "gpu": "D0"}, {"profile": None, "gpu": "error"},
    {"profile": "custom"}, {"profile": "low-power", "locked": True},
])
def test_make_icon_draws_every_state(qapp, kw):
    icon = make_icon(_status(**kw))
    assert isinstance(icon, QIcon) and not icon.isNull()


def _run_result(code=0, err=""):
    m = MagicMock()
    m.returncode = code
    m.stderr = err
    return m


def test_legion_ctl_ok_and_args():
    with patch("legion_power_tray.subprocess.run", return_value=_run_result()) as run:
        assert legion_ctl("profile", "max-power") is None
    assert run.call_args.args[0] == ["sudo", "-n", "/usr/local/bin/legion-ctl", "profile", "max-power"]


def test_legion_ctl_failure_reason_and_sudoers_hint():
    with patch("legion_power_tray.subprocess.run",
               return_value=_run_result(1, "legion-ctl: max-power refused on battery\n")):
        assert legion_ctl("profile", "max-power") == "legion-ctl: max-power refused on battery"
    with patch("legion_power_tray.subprocess.run",
               return_value=_run_result(1, "sudo: a password is required\n")):
        assert "sudoers.d/legion-ctl" in legion_ctl("clocks", "lock")
    with patch("legion_power_tray.subprocess.run", side_effect=FileNotFoundError("sudo")):
        assert legion_ctl("clocks", "lock")


def test_stop_llama_missing_unit_is_fine():
    with patch("legion_power_tray.subprocess.run",
               return_value=_run_result(5, "Failed to stop llama-server.service: Unit llama-server.service not loaded.")):
        assert stop_llama() is None


def test_enter_gaming_order_and_prior(tmp_path):
    prior = tmp_path / "state" / "prior"
    calls = []
    with patch("legion_power_tray.stop_llama", side_effect=lambda: calls.append("stop")), \
         patch("legion_power_tray.legion_ctl", side_effect=lambda *a: calls.append(" ".join(a))):
        assert enter_gaming("balanced", prior, _supply(tmp_path, 1)) == []
    assert calls == ["stop", "profile max-power", "clocks lock"]
    assert prior.read_text().strip() == "balanced"


def test_enter_gaming_on_battery_touches_nothing(tmp_path):
    with patch("legion_power_tray.stop_llama") as stop, patch("legion_power_tray.legion_ctl") as ctl:
        errors = enter_gaming("balanced", tmp_path / "prior", _supply(tmp_path, 0))
    assert errors and "battery" in errors[0]
    stop.assert_not_called()
    ctl.assert_not_called()


def test_enter_gaming_stops_at_first_failure(tmp_path):
    with patch("legion_power_tray.stop_llama", return_value="stop failed"), \
         patch("legion_power_tray.legion_ctl") as ctl:
        assert enter_gaming("balanced", tmp_path / "prior", _supply(tmp_path, 1)) == ["stop failed"]
    ctl.assert_not_called()


def test_enter_gaming_lock_failure_puts_profile_back(tmp_path):
    with patch("legion_power_tray.stop_llama", return_value=None), \
         patch("legion_power_tray.legion_ctl", side_effect=[None, "clock lock failed", None]) as ctl:
        assert enter_gaming("low-power", tmp_path / "prior", _supply(tmp_path, 1)) == ["clock lock failed"]
    assert [c.args for c in ctl.call_args_list] == [
        ("profile", "max-power"), ("clocks", "lock"), ("profile", "low-power")]


def test_enter_gaming_lock_failure_from_custom_falls_back_to_performance(tmp_path):
    with patch("legion_power_tray.stop_llama", return_value=None), \
         patch("legion_power_tray.legion_ctl", side_effect=[None, "clock lock failed", None]) as ctl:
        enter_gaming("custom", tmp_path / "prior", _supply(tmp_path, 1))
    assert ctl.call_args_list[-1].args == ("profile", "performance")


def test_enter_gaming_from_max_power_keeps_prior(tmp_path):
    prior = tmp_path / "prior"
    prior.write_text("low-power\n")
    with patch("legion_power_tray.stop_llama", return_value=None), \
         patch("legion_power_tray.legion_ctl", return_value=None):
        assert enter_gaming("max-power", prior, _supply(tmp_path, 1)) == []
    assert prior.read_text().strip() == "low-power"


def test_enter_gaming_from_custom_drops_stale_prior(tmp_path):
    prior = tmp_path / "prior"
    prior.write_text("low-power\n")
    with patch("legion_power_tray.stop_llama", return_value=None), \
         patch("legion_power_tray.legion_ctl", return_value=None):
        enter_gaming("custom", prior, _supply(tmp_path, 1))
    assert not prior.exists()


def test_enter_gaming_unwritable_prior_is_reported_not_raised(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    with patch("legion_power_tray.stop_llama") as stop:
        errors = enter_gaming("balanced", blocker / "sub" / "prior", _supply(tmp_path, 1))
    assert errors and "cannot save" in errors[0]
    stop.assert_not_called()


def test_stop_llama_exit_5_and_real_failure():
    with patch("legion_power_tray.subprocess.run", return_value=_run_result(5, "")):
        assert stop_llama() is None
    with patch("legion_power_tray.subprocess.run", return_value=_run_result(1, "Job failed")):
        assert "Job failed" in stop_llama()
    with patch("legion_power_tray.subprocess.run", side_effect=subprocess.TimeoutExpired("systemctl", 30)):
        assert stop_llama()


def _kscreen(outputs):
    m = MagicMock()
    m.stdout = __import__("json").dumps({"outputs": outputs})
    return m


def test_read_refresh_rate_prefers_internal_panel():
    outs = [{"name": "DP-1", "enabled": True, "currentModeId": "1", "modes": [{"id": "1", "refreshRate": 60.0}]},
            {"name": "eDP-1", "enabled": True, "currentModeId": "2", "modes": [{"id": "2", "refreshRate": 240.0}]}]
    with patch("legion_power_tray.subprocess.run", return_value=_kscreen(outs)):
        assert read_refresh_rate() == 240.0


def test_read_refresh_rate_failures():
    with patch("legion_power_tray.subprocess.run", return_value=_kscreen([])):
        assert read_refresh_rate() is None
    bad = MagicMock()
    bad.stdout = "not json"
    with patch("legion_power_tray.subprocess.run", return_value=bad):
        assert read_refresh_rate() is None


def test_leave_gaming_restores_prior_or_performance(tmp_path):
    prior = tmp_path / "prior"
    prior.write_text("low-power\n")
    with patch("legion_power_tray.legion_ctl", return_value=None) as ctl:
        assert leave_gaming(prior) == []
    assert [c.args for c in ctl.call_args_list] == [("clocks", "unlock"), ("profile", "low-power")]
    for bad in ("max-power", "custom", "../x"):
        prior.write_text(bad + "\n")
        with patch("legion_power_tray.legion_ctl", return_value=None) as ctl:
            leave_gaming(prior)
        assert ctl.call_args_list[-1].args == ("profile", "performance")
    with patch("legion_power_tray.legion_ctl", return_value=None) as ctl:
        leave_gaming(tmp_path / "missing")
    assert ctl.call_args_list[-1].args == ("profile", "performance")


def test_timers_never_query_the_gpu(qapp, tmp_path):
    """The hard rule: nothing on a timer may run nvidia-smi (it stalls the machine and can wake the GPU)."""
    from legion_power_tray import PowerTray
    # the real read_status, on a fake sysfs tree, so a GPU query added inside it would fail here
    (tmp_path / "profile").write_text("performance\n")
    dev = tmp_path / "pci" / "0000:02:00.0"; dev.mkdir(parents=True); (dev / "power_state").write_text("D0\n")
    real = legion_power_tray.read_status
    def fake_read_status(pci):
        return real(pci, profile_file=tmp_path / "profile", state_dir=tmp_path, supply_dir=tmp_path,
                    mmio_dir=tmp_path, hwmon_dir=tmp_path, pci_base=str(tmp_path / "pci"))
    with patch("legion_power_tray.read_power_draw", side_effect=AssertionError("GPU queried")), \
         patch("legion_power_tray.read_status", side_effect=fake_read_status), \
         patch("legion_power_tray.read_refresh_rate", return_value=240.0), \
         patch("legion_power_tray.subprocess.run", side_effect=AssertionError("subprocess on a timer")):
        tray = PowerTray("0000:02:00.0")
        tray._poll()
        tray._poll_display()
        tray._rebuild_menu()   # opening the menu doesn't query the GPU either
        assert "Lock GPU clocks" in " ".join(a.text() for a in tray.menu.actions())
        tray.timer.stop()
        tray.display_timer.stop()


def test_stop_llama_disabled_with_empty_unit():
    with patch("legion_power_tray.LLM_UNIT", ""), \
         patch("legion_power_tray.subprocess.run", side_effect=AssertionError("ran systemctl")):
        assert stop_llama() is None


def test_find_nvidia_3d_controller(tmp_path):
    """Hybrid-mode laptops expose the dGPU as a 3D controller (class 0x0302), not VGA."""
    dev = tmp_path / "0000:01:00.0"; dev.mkdir()
    (dev / "vendor").write_text("0x10de\n"); (dev / "class").write_text("0x030200\n")
    assert find_nvidia_pci_address(sysfs_base=str(tmp_path)) == "0000:01:00.0"


@pytest.mark.parametrize("current,locked,pick,calls", [
    ("max-power", True, "low-power", [("clocks", "unlock"), ("profile", "low-power")]),   # leaving a game for Quiet
    ("low-power", True, "low-power", [("clocks", "unlock")]),            # re-picking Quiet still drops the lock
    ("performance", True, "max-power", [("profile", "max-power")]),      # Extreme keeps the lock
    ("max-power", True, "max-power", []),                                # re-picking Extreme while locked: no-op
    ("max-power", False, "balanced", [("profile", "balanced")]),         # no lock, nothing to unlock
    ("balanced", False, "balanced", []),                                 # checked item, unlocked: no-op
])
def test_profile_pick_drops_clock_lock(qapp, tmp_path, current, locked, pick, calls):
    from legion_power_tray import PowerTray
    prior = tmp_path / "prior"; prior.write_text("low-power\n")
    with patch("legion_power_tray.read_status", return_value=_status(profile="balanced")), \
         patch("legion_power_tray.read_refresh_rate", return_value=None):
        tray = PowerTray("0000:02:00.0")
        tray.timer.stop(); tray.display_timer.stop()
    # the click re-reads the hardware, so the state set here (not the stale one above) decides
    with patch("legion_power_tray.read_status", return_value=_status(profile=current, locked=locked)), \
         patch("legion_power_tray.PRIOR_FILE", prior), \
         patch("legion_power_tray.legion_ctl", return_value=None) as ctl, patch.object(tray, "_notify") as notify:
        tray._on_profile(pick)
    assert [c.args for c in ctl.call_args_list] == calls
    if not calls:
        notify.assert_not_called()
    else:
        assert notify.call_args.args[2].endswith(", GPU clocks unlocked") == (("clocks", "unlock") in calls)
    assert prior.exists() == (("clocks", "unlock") not in calls)   # ending Gaming mode here forgets the old profile


def test_profile_pick_shows_one_error_once(qapp):
    from legion_power_tray import PowerTray
    with patch("legion_power_tray.read_status", return_value=_status(profile="max-power", locked=True)), \
         patch("legion_power_tray.read_refresh_rate", return_value=None):
        tray = PowerTray("0000:02:00.0")
        tray.timer.stop(); tray.display_timer.stop()
        with patch("legion_power_tray.legion_ctl", return_value="sudo: a password is required"), \
             patch.object(tray, "_notify") as notify:
            tray._on_profile("low-power")
    assert notify.call_args.args[1] == ["sudo: a password is required"]


def test_leave_gaming_forgets_prior(tmp_path):
    prior = tmp_path / "prior"; prior.write_text("low-power\n")
    with patch("legion_power_tray.legion_ctl", return_value=None) as ctl:
        assert leave_gaming(prior) == []
    assert ctl.call_args_list[-1].args == ("profile", "low-power") and not prior.exists()


def test_poll_forgets_prior_when_gaming_ends_outside_the_menu(qapp, tmp_path):
    from legion_power_tray import PowerTray
    prior = tmp_path / "prior"; prior.write_text("low-power\n")
    with patch("legion_power_tray.read_status", return_value=_status(profile="max-power", locked=True)), \
         patch("legion_power_tray.read_refresh_rate", return_value=None), patch("legion_power_tray.PRIOR_FILE", prior):
        tray = PowerTray("0000:02:00.0")
        tray.timer.stop(); tray.display_timer.stop()
        tray._poll()
        assert prior.exists()                      # still gaming
    with patch("legion_power_tray.read_status", return_value=_status(profile="balanced", locked=False)), \
         patch("legion_power_tray.PRIOR_FILE", prior):
        tray._poll()                               # Fn+Q: service unlocked, profile changed
    assert not prior.exists()


def test_menu_open_also_forgets_prior_when_gaming_ended(qapp, tmp_path):
    from legion_power_tray import PowerTray
    prior = tmp_path / "prior"; prior.write_text("low-power\n")
    with patch("legion_power_tray.read_status", return_value=_status(profile="max-power", locked=True)), \
         patch("legion_power_tray.read_refresh_rate", return_value=None):
        tray = PowerTray("0000:02:00.0")
        tray.timer.stop(); tray.display_timer.stop()
    with patch("legion_power_tray.read_status", return_value=_status(profile=None, locked=False)), \
         patch("legion_power_tray.PRIOR_FILE", prior), patch("legion_power_tray.read_refresh_rate", return_value=None):
        tray._rebuild_menu()                       # unreadable tick: keep it
    assert prior.exists()
    tray.status = _status(profile="max-power", locked=True)
    with patch("legion_power_tray.read_status", return_value=_status(profile="balanced", locked=False)), \
         patch("legion_power_tray.PRIOR_FILE", prior), patch("legion_power_tray.read_refresh_rate", return_value=None):
        tray._rebuild_menu()                       # opened the menu right after Fn+Q
    assert not prior.exists()
