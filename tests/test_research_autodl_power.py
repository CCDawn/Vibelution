#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "research_autodl_power.mjs"
NODE = shutil.which("node") or "node"
SECRET = "TOPSECRET-row-token-should-never-appear"
BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000


_FAKE_ADAPTER = r'''
import fs from 'node:fs';

const callsPath = __CALLS_PATH__;
const scenarioPath = __SCENARIO_PATH__;
const clone = value => JSON.parse(JSON.stringify(value));
function record(entry) {
  fs.appendFileSync(callsPath, JSON.stringify(entry) + '\n');
}
function nameMatches(spec, text) {
  if (spec instanceof RegExp) return spec.test(text);
  if (typeof spec === 'string') return text === spec;
  return true;
}
function textMatches(spec, text) {
  if (spec instanceof RegExp) return spec.test(text);
  return String(text).includes(String(spec));
}

export class AutoDLBrowserAdapter {
  constructor(runtimeDir) {
    record({ event: 'constructor', runtimeDir });
    this.scenario = JSON.parse(fs.readFileSync(scenarioPath, 'utf8'));
    this.state = clone(this.scenario.state);
    this.rowTextIndex = 0;
    this.activeDialog = this.scenario.initialDialog ? clone(this.scenario.initialDialog) : null;
    this.dialogAction = this.scenario.initialDialog ? (this.scenario.initialDialog.action || 'wrong') : null;
    this.page = this.makePage();
  }

  makePage() {
    const adapter = this;
    const page = {
      locator(selector) {
        const isAny = selector.includes('.el-message-box');
        return adapter.makeDialogLocator(isAny ? 'any' : 'timer', null);
      },
      async waitForTimeout(ms) {
        record({ event: 'wait', ms });
      },
      keyboard: {
        async press(key) {
          record({ event: 'key', key });
          adapter.activeDialog = null;
          adapter.dialogAction = null;
        },
      },
    };
    return page;
  }

  dialogAllowed(kind) {
    if (!this.activeDialog) return null;
    const type = this.activeDialog.type || 'wrong';
    if (kind === 'any') return this.activeDialog;
    if (kind === 'timer' && (type === 'timer' || type === 'wrongTimer')) return this.activeDialog;
    return null;
  }

  filteredDialog(kind, filter) {
    const dialog = this.dialogAllowed(kind);
    if (!dialog) return null;
    if (filter && filter.hasText !== undefined) {
      const text = `${dialog.prompt}\n${dialog.label || ''}`;
      if (!textMatches(filter.hasText, text)) return null;
    }
    return dialog;
  }

  makeDialogLocator(kind, filter) {
    const adapter = this;
    return {
      filter(spec) {
        return adapter.makeDialogLocator(kind, spec);
      },
      first() {
        return this;
      },
      last() {
        return this;
      },
      async count() {
        return adapter.filteredDialog(kind, filter) ? 1 : 0;
      },
      async innerText() {
        const dialog = adapter.filteredDialog(kind, filter);
        if (!dialog) throw new Error('dialog missing');
        return dialog.prompt;
      },
      locator(selector) {
        if (!selector.includes('input')) throw new Error('unsupported locator');
        return adapter.makeInputLocator(kind, filter);
      },
      getByRole(role, options = {}) {
        return adapter.makeDialogButtonLocator(kind, filter, options.name ?? null);
      },
    };
  }

  makeInputLocator(kind, filter) {
    const adapter = this;
    return {
      first() {
        return this;
      },
      last() {
        return this;
      },
      async count() {
        const dialog = adapter.filteredDialog(kind, filter);
        return dialog && dialog.hasInput ? 1 : 0;
      },
      async inputValue() {
        const dialog = adapter.filteredDialog(kind, filter);
        if (!dialog) throw new Error('input missing');
        return dialog.value ?? '';
      },
      async fill(value) {
        const dialog = adapter.filteredDialog(kind, filter);
        if (!dialog) throw new Error('input missing');
        dialog.value = String(value);
        record({ event: 'input_fill', value: String(value) });
      },
      async press(key) {
        record({ event: 'input_press', key });
      },
      async blur() {
        record({ event: 'input_blur' });
      },
    };
  }

  makeDialogButtonLocator(kind, filter, name) {
    const adapter = this;
    function names() {
      const dialog = adapter.filteredDialog(kind, filter);
      if (!dialog) return [];
      return (dialog.buttons || []).filter(candidate => name === null || nameMatches(name, candidate));
    }
    return {
      async count() {
        return names().length;
      },
      async allTextContents() {
        const dialog = adapter.filteredDialog(kind, filter);
        return dialog ? [...(dialog.buttons || [])] : [];
      },
      async click() {
        const matched = names();
        if (matched.length !== 1) throw new Error('button missing or ambiguous');
        adapter.clickDialogButton(matched[0]);
      },
    };
  }

  makeRow(snapshot) {
    const adapter = this;
    return {
      async count() {
        if (Array.isArray(adapter.scenario.rowCounts) && adapter.scenario.rowCounts.length) {
          return adapter.scenario.rowCounts.shift();
        }
        return adapter.scenario.rowCount ?? 1;
      },
      async innerText() {
        if (Array.isArray(adapter.scenario.rowTexts) && adapter.scenario.rowTexts.length) {
          const index = Math.min(adapter.rowTextIndex++, adapter.scenario.rowTexts.length - 1);
          return adapter.scenario.rowTexts[index];
        }
        return snapshot.text;
      },
      filter(spec = {}) {
        record({ event: 'row_filter', hasText: spec.hasText ?? null });
        if (adapter.scenario.rowFilterMissing === true) {
          return {
            async count() { return 0; },
            async innerText() { throw new Error('row missing'); },
            getByText() { return { async count() { return 0; } }; },
            getByRole() { return { async count() { return 0; } }; },
          };
        }
        if (spec.hasText !== undefined && !textMatches(spec.hasText, snapshot.text)) {
          return {
            async count() { return 0; },
            async innerText() { throw new Error('row missing'); },
            getByText() { return { async count() { return 0; } }; },
            getByRole() { return { async count() { return 0; } }; },
          };
        }
        return this;
      },
      getByText(text) {
        const present = (adapter.scenario.rowButtons ?? ['设置定时关机', '关机']).includes(text);
        return {
          async count() {
            return present ? 1 : 0;
          },
          async click() {
            if (!present) throw new Error('text button missing');
            record({ event: 'click', target: 'arm_button' });
            adapter.openDialog('timer');
          },
        };
      },
      getByRole(role, options = {}) {
        const matched = (adapter.scenario.rowButtons ?? ['设置定时关机', '关机'])
          .filter(candidate => options.name === undefined || nameMatches(options.name, candidate));
        return {
          async count() {
            return matched.length;
          },
          async click() {
            if (matched.length !== 1) throw new Error('row button missing or ambiguous');
            const chosen = matched[0];
            record({ event: 'click', target: 'row_button', button: chosen });
            if (chosen === '关机' || chosen === '立即关机') {
              if (adapter.scenario.directStopOnRowClick === true) {
                adapter.applyStopPlan(adapter.scenario.afterStopConfirm || { type: 'stopped' });
              } else {
                adapter.openDialog('stop');
              }
            }
            else adapter.openDialog('other');
          },
        };
      },
    };
  }

  openDialog(kind) {
    const source = kind === 'timer' ? this.scenario.timerDialog : kind === 'stop' ? this.scenario.stopDialog : null;
    if (source && source.open === false) return;
    const defaults = kind === 'timer'
      ? { type: 'timer', prompt: '定时关机\n请选择关机时间', buttons: ['取消', '确定'], hasInput: true, value: '' }
      : { type: 'stop', prompt: '确认立即关机？', buttons: ['取消', '确定'], hasInput: false };
    const dialog = { ...defaults, ...(source || {}) };
    this.activeDialog = clone(dialog);
    this.dialogAction = kind;
    if (kind === 'stop' && this.scenario.directStopOnRowClick === true) {
      this.applyStopPlan(this.scenario.afterStopConfirm || { type: 'stopped' });
    }
  }

  clickDialogButton(name) {
    const dialog = this.activeDialog;
    record({
      event: 'click', target: 'dialog_button', action: this.dialogAction, button: name,
      inputValue: dialog?.value ?? null,
    });
    const action = this.dialogAction;
    this.activeDialog = null;
    this.dialogAction = null;
    if (action === 'timer') {
      if (this.scenario.timerConfirmThrows === true) throw new Error(this.scenario.throwMessage || 'secret');
      this.applyTimerPlan(this.scenario.afterTimerConfirm || { type: 'fromInput' }, dialog?.value ?? '');
    } else if (action === 'stop') {
      if (this.scenario.stopConfirmThrows === true) throw new Error(this.scenario.throwMessage || 'secret');
      this.applyStopPlan(this.scenario.afterStopConfirm || { type: 'stopped' });
    }
  }

  applyTimerPlan(plan, value) {
    if (!plan || plan.type === 'none') return;
    if (plan.type === 'fixed') {
      this.state = clone(plan.state);
      return;
    }
    if (plan.type === 'fromInput') {
      const template = plan.template ?? `定时关机 {{INPUT}}`;
      const extra = template.replaceAll('{{INPUT}}', String(value));
      this.state = {
        info: clone(plan.info || this.state.info),
        text: `${this.state.text}\n${extra}`,
      };
    }
  }

  applyStopPlan(plan) {
    if (!plan || plan.type === 'none' || plan.type === 'noop') return;
    if (plan.type === 'changeHost') {
      this.state.info = { ...this.state.info, hostNumber: plan.hostNumber || '88机' };
      this.state.text = this.state.text.replace(this.state.info.hostNumber, plan.hostNumber || '88机');
      return;
    }
    if (plan.type === 'changeGpu') {
      this.state.info = { ...this.state.info, gpuModel: plan.gpuModel || 'RTX 5090 D' };
      return;
    }
    if (plan.type === 'failed') {
      this.state.info = { ...this.state.info, stopped: false, running: false, failed: true };
      return;
    }
    if (plan.type === 'transitional') {
      this.state.info = { ...this.state.info, stopped: false, running: false, failed: false, progress: '关机中' };
      return;
    }
    if (plan.type === 'stopped') {
      this.state.info = { ...this.state.info, stopped: true, running: false, failed: false, progress: '' };
      if (plan.text !== undefined) this.state.text = plan.text;
      else this.state.text = this.state.text.replace(/运行中/g, '已关机');
    }
  }

  async login() {
    record({ event: 'login' });
    if (this.scenario.loginThrows) throw new Error(this.scenario.throwMessage || 'secret');
    return { session: { state: 'unchecked' } };
  }

  async checkLogin() {
    record({ event: 'checkLogin' });
    return { session: { state: this.scenario.sessionState || 'ready' } };
  }

  async findInstanceRow(id, expectedModel) {
    record({
      event: 'findInstanceRow',
      id,
      expectedModel: expectedModel === undefined ? null : expectedModel,
    });
    if (this.scenario.findThrows) throw new Error(this.scenario.throwMessage || 'secret');
    const snapshot = clone(this.state);
    return { info: clone(snapshot.info), row: this.makeRow(snapshot) };
  }

  async close() {
    record({ event: 'close' });
  }
}
'''


def iso_utc(ms: int) -> str:
    whole, millis = divmod(int(ms), 1000)
    return datetime.fromtimestamp(whole, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{millis:03d}Z"


def beijing_text(ms: int) -> str:
    return datetime.fromtimestamp((int(ms) + BEIJING_OFFSET_MS) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def evidence_digest(
    result: dict[str, Any],
    *,
    info: dict[str, Any],
    machine_id: str,
    row_text: str,
    state: str,
    scheduled_for_ms: int | None = None,
    stopped_at_ms: int | None = None,
    stopped_at_basis: str | None = None,
) -> str:
    evidence: dict[str, Any] = {
        "schema": 1,
        "kind": "autodl_power_read_observation",
        "instanceUuid": info["id"],
        "machineId": machine_id,
        "hostNumber": info["hostNumber"],
        "gpuModel": info["gpuModel"],
        "region": info["region"],
        "gpuCount": info["gpuCount"],
        "powerState": state,
        "rowText": row_text.replace("\r\n", "\n").replace("\r", "\n"),
        "observedAtMs": result["observedAtMs"],
    }
    if scheduled_for_ms is not None:
        evidence["scheduledForMs"] = scheduled_for_ms
    if stopped_at_ms is not None:
        evidence["stoppedAtMs"] = stopped_at_ms
        evidence["stoppedAtBasis"] = stopped_at_basis
    raw = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class PowerHarness:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.adapter_dir = root / "a"
        self.runtime_dir = root / "runtime-chrome"
        module_dir = self.adapter_dir / "src" / "adapters"
        module_dir.mkdir(parents=True)
        self.runtime_dir.mkdir()
        self.scenario_path = root / "scenario.json"
        self.calls_path = root / "calls.jsonl"
        self.binding_path = root / "binding.json"
        self.order_path = root / "job" / "state.json"
        self.order_path.parent.mkdir()
        fake_source = _FAKE_ADAPTER.replace("__CALLS_PATH__", json.dumps(str(self.calls_path))).replace(
            "__SCENARIO_PATH__", json.dumps(str(self.scenario_path))
        )
        (module_dir / "autodl.mjs").write_text(fake_source, encoding="utf-8")

    def reset_calls(self) -> None:
        if self.calls_path.exists():
            self.calls_path.unlink()

    def configure(self, state: dict[str, Any], **extra: Any) -> None:
        scenario = {"state": state, **extra}
        self.scenario_path.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")

    def write_binding(self, binding: dict[str, Any]) -> None:
        self.binding_path.write_text(json.dumps(binding, ensure_ascii=False), encoding="utf-8")

    def write_order(self, order: dict[str, Any] | str) -> None:
        if isinstance(order, str):
            self.order_path.write_text(order, encoding="utf-8")
        else:
            self.order_path.write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in self.calls_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def run(self, command: str = "status", *, extra_args: list[str] | None = None, timeout: int = 20) -> tuple[int, dict[str, Any], str]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        args = [
            NODE,
            str(SCRIPT),
            command,
            "--adapter-dir",
            str(self.adapter_dir),
            "--runtime-dir",
            str(self.runtime_dir),
            "--binding",
            str(self.binding_path),
            "--order",
            str(self.order_path),
        ]
        if extra_args is not None:
            args = [NODE, str(SCRIPT), *extra_args]
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            creationflags=creationflags,
            check=False,
        )
        lines = completed.stdout.splitlines()
        if len(lines) != 1:
            raise AssertionError(f"expected one stdout JSON line, got {len(lines)}; stdout={completed.stdout!r}; stderr={completed.stderr!r}")
        return completed.returncode, json.loads(lines[0]), completed.stderr


class ResearchAutodlPowerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="vibelution-autodl-power-")
        self.root = Path(self.temp.name)
        self.now_ms = int(time.time() * 1000)
        self.machine_id = "machinea1"
        self.instance_uuid = "machinea1-abcdef12"
        self.host_number = "77机"
        self.gpu_model = "RTX 4090 D"
        self.deadline_ms = self.now_ms + 37 * 60 * 1000 + 45_678
        self.binding = {
            "jobId": "job-a",
            "teamId": "team-r4",
            "specHash": "a" * 64,
            "quoteDigest": "b" * 64,
            "instanceUuid": self.instance_uuid,
            "machineId": self.machine_id,
            "startedAtMs": self.now_ms - 60_000,
            "deadlineMs": self.deadline_ms,
            "hourlyMills": 1570,
            "maxTotalCents": 250,
        }
        self.order = {
            "status": "accepted",
            "operation": "create",
            "copyDataDisk": False,
            "optimizeSparseFiles": False,
            "attempt": "1234abcd-1234-4234-8234-123456789abc",
            "name": "autodl-new-1234abcd",
            "machineId": self.machine_id,
            "region": "westb",
            "imageUuid": "image-1234-abcd",
            "extraDataDiskGb": 0,
            "quote": {"gpuHourlyCny": 1.57, "diskDailyCny": 0},
            "createdAt": iso_utc(self.now_ms - 120_000),
            "instanceUuid": self.instance_uuid,
            "acceptedAt": iso_utc(self.now_ms - 60_000),
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def state(self, *, running: bool = True, stopped: bool = False, progress: str = "", host_number: str | None = None, gpu_count: int = 1) -> dict[str, Any]:
        host = self.host_number if host_number is None else host_number
        info = {
            "id": self.instance_uuid,
            "region": "内蒙B区",
            "gpuModel": self.gpu_model,
            "gpuCount": gpu_count,
            "hostNumber": host,
            "stopped": stopped,
            "running": running,
            "failed": False,
            "progress": progress,
        }
        status = "已关机" if stopped else "运行中" if running else "处理中"
        text = (
            "实例ID/名称\n"
            f"内蒙B区 / {host}\n"
            f"{self.instance_uuid}\n"
            "autodl-new-1234abcd\n"
            f"{self.gpu_model} × {gpu_count}\n"
            f"状态\n{status}\n{SECRET}"
        )
        return {"info": info, "text": text}

    def prepare(self, state: dict[str, Any], **scenario: Any) -> tuple[PowerHarness, dict[str, Any], dict[str, Any]]:
        harness = PowerHarness(self.root / f"case-{time.time_ns()}")
        harness.configure(state, **scenario)
        harness.write_binding(self.binding)
        harness.write_order(self.order)
        return harness, self.binding, self.order

    def test_status_running_hashes_read_only_evidence_and_redacts(self) -> None:
        state = self.state()
        harness, _, _ = self.prepare(state)
        rc, result, stderr = harness.run("status")
        self.assertEqual(rc, 0, result)
        self.assertEqual(stderr, "")
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["instanceUuid"], self.instance_uuid)
        self.assertEqual(result["machineId"], self.machine_id)
        self.assertEqual(result["hostNumber"], self.host_number)
        self.assertEqual(result["gpuModel"], self.gpu_model)
        self.assertEqual(result["gpuCount"], 1)
        self.assertNotIn("scheduledForMs", result)
        self.assertEqual(
            result["sourceSha256"],
            evidence_digest(result, info=state["info"], machine_id=self.machine_id, row_text=state["text"], state="running"),
        )
        self.assertNotIn(SECRET, json.dumps(result, ensure_ascii=False))
        calls = harness.calls()
        self.assertEqual(calls[0]["event"], "constructor")
        self.assertEqual(Path(calls[0]["runtimeDir"]), harness.runtime_dir)
        self.assertEqual([c["event"] for c in calls if c["event"] == "findInstanceRow"], ["findInstanceRow"])
        find = next(c for c in calls if c["event"] == "findInstanceRow")
        self.assertEqual(find["id"], self.instance_uuid)
        self.assertIsNone(find["expectedModel"])
        self.assertFalse(any(c.get("event") == "click" for c in calls))

    def test_status_shutdown_marks_first_observed_upper_bound(self) -> None:
        state = self.state(running=False, stopped=True)
        harness, _, _ = self.prepare(state)
        rc, result, stderr = harness.run("status")
        self.assertEqual(rc, 0, result)
        self.assertEqual(stderr, "")
        self.assertEqual(result["status"], "shutdown")
        self.assertEqual(
            set(result),
            {"instanceUuid", "machineId", "status", "stoppedAtMs", "observedAtMs", "sourceSha256", "stoppedAtBasis"},
        )
        self.assertEqual(result["stoppedAtMs"], result["observedAtMs"])
        self.assertEqual(result["stoppedAtBasis"], "first_observed_upper_bound")
        self.assertEqual(
            result["sourceSha256"],
            evidence_digest(
                result,
                info=state["info"],
                machine_id=self.machine_id,
                row_text=state["text"],
                state="shutdown",
                stopped_at_ms=result["stoppedAtMs"],
                stopped_at_basis=result["stoppedAtBasis"],
            ),
        )
        self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_status_shutdown_uses_explicit_beijing_platform_time(self) -> None:
        stop_ms = (self.now_ms // 1000 - 600) * 1000
        state = self.state(running=False, stopped=True)
        state["text"] = state["text"].replace("已关机", f"已关机\n关机时间：{beijing_text(stop_ms)}")
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("status")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["stoppedAtBasis"], "platform_reported")
        self.assertEqual(result["stoppedAtMs"], stop_ms)
        self.assertLessEqual(result["stoppedAtMs"], result["observedAtMs"])

    def test_status_shutdown_does_not_treat_release_deadline_as_stop_time(self) -> None:
        release_ms = (self.now_ms // 1000 - 900) * 1000
        state = self.state(running=False, stopped=True)
        state["text"] = state["text"].replace(
            "已关机", f"已关机\n释放时间/停机时间：{beijing_text(release_ms)}"
        )
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("status")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["stoppedAtBasis"], "first_observed_upper_bound")
        self.assertEqual(result["stoppedAtMs"], result["observedAtMs"])
        self.assertNotEqual(result["stoppedAtMs"], release_ms)

    def test_status_shutdown_requires_seconds_before_claiming_platform_time(self) -> None:
        stop_ms = (self.now_ms // 1000 - 600) * 1000
        state = self.state(running=False, stopped=True)
        state["text"] = state["text"].replace("已关机", f"已关机\n关机时间：{beijing_text(stop_ms)[:16]}")
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("status")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["stoppedAtBasis"], "first_observed_upper_bound")
        self.assertEqual(result["stoppedAtMs"], result["observedAtMs"])

    def test_arm_uses_dynamic_deadline_and_verifies_explicit_page_time(self) -> None:
        state = self.state()
        harness, _, _ = self.prepare(
            state,
            rowButtons=["删除实例", "设置定时关机", "关机"],
            timerDialog={"type": "timer", "prompt": "定时关机\n请选择时间", "buttons": ["取消", "确定"], "hasInput": True, "value": ""},
            afterTimerConfirm={"type": "fromInput"},
        )
        rc, result, stderr = harness.run("arm")
        self.assertEqual(rc, 0, result)
        self.assertEqual(stderr, "")
        expected = (self.deadline_ms // 60_000) * 60_000
        self.assertEqual(result["status"], "armed")
        self.assertEqual(result["instanceUuid"], self.instance_uuid)
        self.assertEqual(result["machineId"], self.machine_id)
        self.assertEqual(result["deadlineMs"], self.deadline_ms)
        self.assertEqual(result["scheduledForMs"], expected)
        self.assertLessEqual(result["scheduledForMs"], result["deadlineMs"])
        self.assertEqual(result["hostNumber"], self.host_number)
        self.assertEqual(result["gpuModel"], self.gpu_model)
        self.assertEqual(result["gpuCount"], 1)
        calls = harness.calls()
        fills = [c for c in calls if c["event"] == "input_fill"]
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["value"], beijing_text(expected)[:16] + ":00")
        clicks = [c for c in calls if c["event"] == "click"]
        self.assertEqual([c["target"] for c in clicks], ["arm_button", "dialog_button"])
        self.assertEqual(clicks[1]["button"], "确定")
        armed_row = f"{state['text']}\n定时关机 {beijing_text(expected)}"
        self.assertEqual(
            result["sourceSha256"],
            evidence_digest(
                result,
                info=state["info"],
                machine_id=self.machine_id,
                row_text=armed_row,
                state="running",
                scheduled_for_ms=expected,
            ),
        )

    def test_arm_existing_timer_inside_window_is_idempotent(self) -> None:
        target = (self.deadline_ms // 60_000) * 60_000
        state = self.state()
        state["text"] += f"\n定时关机 {beijing_text(target)}"
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("arm")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["status"], "armed")
        self.assertEqual(result["scheduledForMs"], target)
        self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_arm_reads_explicit_shutdown_labels_without_clicking(self) -> None:
        target = (self.deadline_ms // 60_000) * 60_000
        for label, suffix in (
            ("label prefix", f"定时关机：{beijing_text(target)}"),
            ("shutdown prefix", f"关机 {beijing_text(target)[:16]}"),
        ):
            with self.subTest(label):
                state = self.state()
                state["text"] += f"\n{suffix}"
                harness, _, _ = self.prepare(state)
                rc, result, _ = harness.run("arm")
                self.assertEqual(rc, 0, result)
                self.assertEqual(result["scheduledForMs"], target)
                self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_arm_existing_timer_after_deadline_is_rejected_without_change(self) -> None:
        late = ((self.deadline_ms + 60_000) // 60_000) * 60_000
        state = self.state()
        state["text"] += f"\n定时关机 {beijing_text(late)}"
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("arm")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "existing_timer_after_deadline")
        self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_arm_rejects_wrong_dialog_and_prefilled_existing_timer(self) -> None:
        with self.subTest("wrong dialog"):
            harness, _, _ = self.prepare(
                self.state(),
                timerDialog={"type": "wrongTimer", "prompt": "定时关机\n将释放实例", "buttons": ["确定"], "hasInput": True},
            )
            rc, result, _ = harness.run("arm")
            self.assertNotEqual(rc, 0)
            self.assertEqual(result["error"]["code"], "unexpected_arm_dialog")
            clicks = [c for c in harness.calls() if c["event"] == "click"]
            self.assertEqual([c["target"] for c in clicks], ["arm_button"])
        with self.subTest("wrong timer button"):
            harness, _, _ = self.prepare(
                self.state(),
                timerDialog={"type": "timer", "prompt": "定时关机", "buttons": ["删除实例", "确定"], "hasInput": True},
            )
            rc, result, _ = harness.run("arm")
            self.assertNotEqual(rc, 0)
            self.assertEqual(result["error"]["code"], "unexpected_arm_dialog")
            clicks = [c for c in harness.calls() if c["event"] == "click"]
            self.assertEqual([c["target"] for c in clicks], ["arm_button"])
        with self.subTest("prefilled"):
            harness, _, _ = self.prepare(
                self.state(),
                timerDialog={"type": "timer", "prompt": "定时关机", "buttons": ["确定"], "hasInput": True, "value": "2099-01-01 00:00:00"},
            )
            rc, result, _ = harness.run("arm")
            self.assertNotEqual(rc, 0)
            self.assertEqual(result["error"]["code"], "existing_timer_unverified")
            clicks = [c for c in harness.calls() if c["event"] in {"click", "input_fill"}]
            self.assertEqual([c["event"] for c in clicks], ["click"])
        with self.subTest("negation cannot hide a later destructive action"):
            harness, _, _ = self.prepare(
                self.state(),
                timerDialog={
                    "type": "timer",
                    "prompt": "定时关机\n不会删除数据并释放实例",
                    "buttons": ["确定"],
                    "hasInput": True,
                },
            )
            rc, result, _ = harness.run("arm")
            self.assertNotEqual(rc, 0)
            self.assertEqual(result["error"]["code"], "unexpected_arm_dialog")
            clicks = [c for c in harness.calls() if c["event"] == "click"]
            self.assertEqual([c["target"] for c in clicks], ["arm_button"])

    def test_arm_does_not_confirm_if_row_stops_running(self) -> None:
        state = self.state()
        changed = state["text"].replace("运行中", "关机中")
        harness, _, _ = self.prepare(state, rowTexts=[state["text"], state["text"], state["text"], changed])
        rc, result, _ = harness.run("arm")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "instance_changed_before_confirm")
        clicks = [c for c in harness.calls() if c["event"] == "click"]
        self.assertEqual([c["target"] for c in clicks], ["arm_button"])

    def test_arm_rejects_page_time_later_than_deadline_and_never_retries_confirm(self) -> None:
        late = ((self.deadline_ms + 120_000) // 60_000) * 60_000
        state = self.state()
        state["text"] += f"\n定时关机 {beijing_text(late)}"
        harness, _, _ = self.prepare(self.state(), afterTimerConfirm={"type": "fixed", "state": state})
        rc, result, _ = harness.run("arm")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "armed_after_deadline")
        clicks = [c for c in harness.calls() if c["event"] == "click"]
        self.assertEqual([c["target"] for c in clicks], ["arm_button", "dialog_button"])

    def test_arm_confirm_without_readback_is_not_success_and_is_not_repeated(self) -> None:
        harness, _, _ = self.prepare(self.state(), afterTimerConfirm={"type": "none"})
        rc, result, _ = harness.run("arm")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "arm_unconfirmed")
        clicks = [c for c in harness.calls() if c["event"] == "click"]
        self.assertEqual([c["target"] for c in clicks], ["arm_button", "dialog_button"])

    def test_stop_requires_readback_confirmation_and_clicks_only_immediate_shutdown(self) -> None:
        state = self.state()
        harness, _, _ = self.prepare(
            state,
            rowButtons=["删除实例", "关机", "设置定时关机"],
            stopDialog={"type": "stop", "prompt": "确认立即关机？关机后不会释放实例", "buttons": ["取消", "确定"], "hasInput": False},
            afterStopConfirm={"type": "stopped"},
        )
        rc, result, stderr = harness.run("stop")
        self.assertEqual(rc, 0, result)
        self.assertEqual(stderr, "")
        self.assertEqual(result["status"], "shutdown")
        self.assertEqual(
            set(result),
            {"instanceUuid", "machineId", "status", "stoppedAtMs", "observedAtMs", "sourceSha256", "stoppedAtBasis"},
        )
        self.assertEqual(result["instanceUuid"], self.instance_uuid)
        self.assertEqual(result["machineId"], self.machine_id)
        self.assertEqual(result["stoppedAtBasis"], "first_observed_upper_bound")
        self.assertEqual(result["stoppedAtMs"], result["observedAtMs"])
        stopped_state = self.state(running=False, stopped=True)
        self.assertEqual(
            result["sourceSha256"],
            evidence_digest(
                result,
                info=stopped_state["info"],
                machine_id=self.machine_id,
                row_text=stopped_state["text"],
                state="shutdown",
                stopped_at_ms=result["stoppedAtMs"],
                stopped_at_basis=result["stoppedAtBasis"],
            ),
        )
        calls = harness.calls()
        clicks = [c for c in calls if c["event"] == "click"]
        self.assertEqual([c.get("button") for c in clicks], ["关机", "确定"])
        self.assertFalse(any(c.get("button") == "删除实例" or c.get("target") == "arm_button" for c in calls))
        self.assertTrue(any(c.get("event") == "wait" for c in calls))
        self.assertIn({"event": "row_filter", "hasText": self.instance_uuid}, calls)

    def test_stop_blocks_destructive_or_timed_dialogs_without_confirm(self) -> None:
        cases = [
            ("release prompt", {"prompt": "确认关机并释放实例？", "buttons": ["取消", "确定"]}, "unexpected_shutdown_dialog"),
            ("timer prompt", {"prompt": "确认定时关机？", "buttons": ["取消", "确定"]}, "unexpected_shutdown_dialog"),
            ("delete button", {"prompt": "确认关机？", "buttons": ["删除实例", "确定"]}, "unexpected_shutdown_dialog"),
            (
                "negation bypass",
                {"prompt": "确认关机？不会删除数据并释放实例", "buttons": ["取消", "确定"]},
                "unexpected_shutdown_dialog",
            ),
        ]
        for label, dialog, expected in cases:
            with self.subTest(label):
                harness, _, _ = self.prepare(
                    self.state(),
                    stopDialog={"type": "stop", "hasInput": False, **dialog},
                    afterStopConfirm={"type": "stopped"},
                )
                rc, result, _ = harness.run("stop")
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], expected)
                clicks = [c for c in harness.calls() if c["event"] == "click"]
                self.assertEqual([c.get("button") for c in clicks], ["关机"])

    def test_stop_does_not_confirm_if_row_is_no_longer_running(self) -> None:
        state = self.state()
        changed = state["text"].replace("运行中", "关机中")
        harness, _, _ = self.prepare(
            state,
            rowTexts=[state["text"], state["text"], state["text"], changed],
            afterStopConfirm={"type": "stopped"},
        )
        rc, result, _ = harness.run("stop")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "shutdown_unconfirmed")
        clicks = [c for c in harness.calls() if c.get("event") == "click"]
        self.assertEqual([c.get("button") for c in clicks], ["关机"])

    def test_stop_request_without_stopped_readback_is_not_success_or_repeated(self) -> None:
        harness, _, _ = self.prepare(self.state(), afterStopConfirm={"type": "noop"})
        rc, result, _ = harness.run("stop")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "shutdown_unconfirmed")
        clicks = [c for c in harness.calls() if c["event"] == "click"]
        self.assertEqual([c.get("button") for c in clicks], ["关机", "确定"])

    def test_stop_when_already_shutdown_is_idempotent(self) -> None:
        harness, _, _ = self.prepare(self.state(running=False, stopped=True))
        rc, result, _ = harness.run("stop")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["status"], "shutdown")
        self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_stop_direct_shutdown_still_requires_readback(self) -> None:
        harness, _, _ = self.prepare(
            self.state(),
            stopDialog={"open": False},
            directStopOnRowClick=True,
            afterStopConfirm={"type": "stopped"},
        )
        rc, result, _ = harness.run("stop")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["status"], "shutdown")
        clicks = [c for c in harness.calls() if c["event"] == "click"]
        self.assertEqual([c.get("button") for c in clicks], ["关机"])

    def test_existing_dialog_blocks_action_before_any_click(self) -> None:
        for command in ("arm", "stop"):
            with self.subTest(command):
                harness, _, _ = self.prepare(
                    self.state(),
                    initialDialog={"type": "wrong", "prompt": "别的弹窗", "buttons": ["确定"]},
                )
                rc, result, _ = harness.run(command)
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], "unexpected_existing_dialog")
                self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_instance_change_during_readback_is_rejected(self) -> None:
        harness, _, _ = self.prepare(self.state(), afterStopConfirm={"type": "changeHost", "hostNumber": "88机"})
        rc, result, _ = harness.run("stop")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "instance_changed")

    def test_row_name_and_host_evidence_must_match_order_and_parser(self) -> None:
        cases = [
            ("name", "autodl-new-1234abcd", "autodl-new-deadbeef", "instance_row_name_mismatch"),
            ("host", "77机", "88机", "instance_row_host_mismatch"),
            ("uuid", self.instance_uuid, "machinea1-99999999", "instance_row_identity_mismatch"),
        ]
        for label, old, new, expected in cases:
            with self.subTest(label):
                state = self.state()
                state["text"] = state["text"].replace(old, new, 1)
                harness, _, _ = self.prepare(state)
                rc, result, _ = harness.run("status")
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], expected)

    def test_missing_pinned_target_row_blocks_before_click(self) -> None:
        for command in ("arm", "stop"):
            with self.subTest(command):
                harness, _, _ = self.prepare(self.state(), rowFilterMissing=True)
                rc, result, _ = harness.run(command)
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], "instance_row_ambiguous")
                self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_row_identity_card_and_quote_mismatches_fail_closed_before_click(self) -> None:
        cases: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, str]] = [
            ("pending order", None, {"status": "pending"}, None, "order_status_not_accepted"),
            ("clone order", None, {"operation": "clone"}, None, "order_operation_invalid"),
            ("uuid mismatch", None, {"instanceUuid": "machinea1-99999999"}, None, "order_instance_mismatch"),
            ("machine mismatch", None, {"machineId": "machineb2"}, None, "order_machine_mismatch"),
            ("hourly mismatch", None, {"quote": {"gpuHourlyCny": 1.58, "diskDailyCny": 0}}, None, "order_quote_mismatch"),
            ("disk cost", None, {"quote": {"gpuHourlyCny": 1.57, "diskDailyCny": 2}}, None, "order_disk_cost_unverified"),
            ("disk cost unknown", None, {"quote": {"gpuHourlyCny": 1.57, "diskDailyCny": None}}, None, "order_disk_cost_unverified"),
            ("copy disk", None, {"copyDataDisk": True}, None, "order_shape_invalid"),
            ("attempt/name mismatch", None, {"name": "autodl-new-deadbeef"}, None, "order_attempt_name_mismatch"),
            ("unknown order key", None, {"unexpected": True}, None, "order_invalid"),
            ("binding extra key", {"unexpected": 1}, None, None, "binding_invalid"),
            ("binding identity", {"machineId": "machineb2"}, None, None, "binding_identity_invalid"),
            ("row gpu count", None, None, self.state(gpu_count=2), "instance_gpu_count_invalid"),
            ("missing host label", None, None, self.state(host_number=""), "instance_host_label_invalid"),
        ]
        for label, binding_override, order_override, state_override, expected in cases:
            with self.subTest(label):
                harness, binding, order = self.prepare(state_override or self.state())
                binding = {**binding, **(binding_override or {})}
                order = {**order, **(order_override or {})}
                harness.write_binding(binding)
                harness.write_order(order)
                rc, result, _ = harness.run("stop")
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], expected)
                self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_raw_row_hardware_must_still_show_one_card_of_parser_model(self) -> None:
        state = self.state()
        state["text"] = state["text"].replace(self.gpu_model + " × 1", self.gpu_model + " × 2")
        harness, _, _ = self.prepare(state)
        rc, result, _ = harness.run("status")
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["error"]["code"], "instance_row_hardware_mismatch")
        self.assertFalse(any(c.get("event") == "click" for c in harness.calls()))

    def test_duplicate_json_keys_and_bad_cli_arguments_are_blocked(self) -> None:
        harness, _, _ = self.prepare(self.state())
        raw = json.dumps(self.order, ensure_ascii=False).replace('"status": "accepted"', '"status": "pending", "status": "accepted"')
        harness.write_order(raw)
        rc, result, _ = harness.run("status")
        self.assertEqual(rc, 3)
        self.assertEqual(result["error"]["code"], "order_unreadable")
        self.assertEqual(harness.calls(), [])
        rc, result, _ = harness.run("status", extra_args=["status", "--adapter-dir", "relative", "--runtime-dir", "x", "--binding", "y", "--order", "z"])
        self.assertEqual(rc, 2)
        self.assertEqual(result["error"]["code"], "arguments_invalid")

    def test_arm_deadline_in_past_blocks_before_adapter_load(self) -> None:
        harness, binding, _ = self.prepare(self.state())
        binding["startedAtMs"] = self.now_ms - 120_000
        binding["deadlineMs"] = self.now_ms - 1_000
        harness.write_binding(binding)
        rc, result, _ = harness.run("arm")
        self.assertEqual(rc, 3)
        self.assertEqual(result["error"]["code"], "deadline_not_armable")
        self.assertEqual(harness.calls(), [])

    def test_adapter_errors_and_secrets_are_redacted(self) -> None:
        for label, scenario, expected in [
            ("login error", {"loginThrows": True, "throwMessage": SECRET}, "adapter_session_failed"),
            ("not ready", {"sessionState": "login_required"}, "adapter_session_not_ready"),
            ("read error", {"findThrows": True, "throwMessage": SECRET}, "instance_read_failed"),
        ]:
            with self.subTest(label):
                harness, _, _ = self.prepare(self.state(), **scenario)
                rc, result, stderr = harness.run("status")
                self.assertNotEqual(rc, 0)
                self.assertEqual(result["error"]["code"], expected)
                self.assertEqual(stderr, "")
                rendered = json.dumps(result, ensure_ascii=False)
                self.assertNotIn(SECRET, rendered)
                self.assertNotIn(str(self.root), rendered)
                self.assertTrue(any(c.get("event") == "close" for c in harness.calls()))


if __name__ == "__main__":
    unittest.main()
