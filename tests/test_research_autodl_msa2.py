"""Offline acceptance tests for the msa2 AutoDL approval bridge."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SCRIPT = REPO_ROOT / "scripts" / "research_autodl_msa2.py"
ADAPTER_SCRIPT = REPO_ROOT / "scripts" / "research_autodl_once.mjs"
SECRET = "SECRET-TOKEN-DO-NOT-LEAK-7f3a"
PUBLIC_REGION_URL = "https://fe-config-backend.autodl.com/api/v1/autodl/region/tag"
MAIN_HTTP_URLS = [
    PUBLIC_REGION_URL,
    "https://www.autodl.com/api/v1/image/all",
    "https://www.autodl.com/api/v1/user/machine/list",
    "https://www.autodl.com/api/v1/order/price/preview",
    "https://www.autodl.com/api/v1/order/instance/create/payg",
]
SUB_USER_HTTP_URLS = [
    PUBLIC_REGION_URL,
    "https://www.autodl.com/api/v1/sub_user/image/all",
    "https://www.autodl.com/api/v1/sub_user/user/machine/list",
    "https://www.autodl.com/api/v1/sub_user/order/price/preview",
    "https://www.autodl.com/api/v1/sub_user/order/instance/create/payg",
]
MAIN_PLAN_KEYS = {
    "schema_version", "team_id", "batch_id", "job_id", "authorization_id",
    "authorization_digest", "quote_digest", "machine_id", "region", "region_sign",
    "gpu_model", "image_preference", "base_image_uuid", "observed_image",
    "observed_price_cny", "observed_price_mills", "max_hourly_cents",
    "duration_hours", "max_total_cents", "authorization_expires_epoch_ms",
    "quote_expires_epoch_ms", "deadline_epoch_ms", "created_at",
}


def _node() -> str:
    executable = shutil.which("node")
    assert executable, "tests require the locally confirmed Node runtime"
    return executable


def _empty_behavior() -> dict[str, Any]:
    return {
        "secret": SECRET,
        "init_mode": "ok",
        "check_mode": "ok",
        "start_mode": "ok",
        "status_mode": "ok",
        "status_delay_ms": 0,
        "prices": {"img-a": "1.581", "img-b": "0.301"},
        "labels": {"img-a": "Miniconda / CUDA 11.8", "img-b": "PyTorch 2.4"},
        "machines": {"img-a": "machinea1", "img-b": "machineb2"},
        "region_sign": "westb",
        "cuda": "11.8",
        "start_delay_ms": 0,
        "start_state": "confirmed",
        "lib": {
            "quotes": {"machinea1": 1581, "machineb2": 301},
            "outcomes": {},
            "create_uuid": "inst-00001-abcdefgh",
            "machines_empty": False,
            "double_create": False,
            "run_delay_ms": 0,
            "on_quote": {},
            "on_create": {},
        },
    }


_JOB_MJS = r'''
import fs from 'node:fs';
import path from 'node:path';

const behaviorPath = __BEHAVIOR_PATH__;
const callsPath = __CALLS_PATH__;
const behavior = JSON.parse(fs.readFileSync(behaviorPath, 'utf8'));
const [command, jobArg, inputArg] = process.argv.slice(2);
const jobDir = jobArg ? path.resolve(jobArg) : '';

function record(entry) {
  fs.appendFileSync(callsPath, JSON.stringify(entry) + '\n');
}

if (command === 'init') {
  if (behavior.init_mode === 'fail_secret') {
    process.stdout.write(behavior.secret + '\n');
    process.stderr.write(behavior.secret + '\n');
    process.exit(1);
  }
  if (behavior.init_mode === 'partial_fail') {
    fs.mkdirSync(jobDir);
    process.stdout.write(behavior.secret + '\n');
    process.stderr.write(behavior.secret + '\n');
    process.exit(1);
  }
  const input = JSON.parse(fs.readFileSync(inputArg, 'utf8'));
  if (fs.existsSync(jobDir)) {
    process.stderr.write('job directory already exists\n');
    process.exit(1);
  }
  fs.mkdirSync(jobDir);
  const defaults = {
    operation: 'create', sourceInstanceUuid: '', regionName: '', gpuModel: '',
    gpuCount: 1, maxGpuHourlyCny: 0, maxDiskDailyCny: 0, extraDataDiskGb: 0,
    minGpuMemoryGb: 0, minCpuCores: 0, minMemoryGb: 0, machineIds: [],
    pollIntervalMs: 2000, requestTimeoutMs: 15000, createTimeoutMs: 30000,
    imagePreference: '', baseImageUuid: '', copyDataDisk: true, optimizeSparseFiles: true,
  };
  const config = {...defaults, ...input, ...(behavior.init_config_patch || {})};
  fs.writeFileSync(path.join(jobDir, 'config.json'), JSON.stringify(config, null, 2) + '\n', {flag: 'wx'});
  if (!behavior.init_skip_account) {
    const account = Object.prototype.hasOwnProperty.call(behavior, 'init_account')
      ? behavior.init_account : {subUser: input.subUser === true};
    fs.writeFileSync(path.join(jobDir, 'account.json'), JSON.stringify(account) + '\n', {flag: 'wx'});
  }
  record({script: 'job', command, job: jobDir, config});
  process.stdout.write('任务已初始化：' + jobDir + '\n');
} else if (command === 'start') {
  record({script: 'job', command, job: jobDir});
  function completeStart() {
    if (behavior.start_mode === 'fail_secret') {
      process.stdout.write(behavior.secret + '\n');
      process.stderr.write(behavior.secret + '\n');
      process.exit(1);
    }
    if (behavior.start_mode === 'bad_json') {
      process.stdout.write(JSON.stringify({pid: 43210, mode: 'buy', job: jobDir, extra: behavior.secret}) + '\n');
      return;
    }
    if (behavior.start_mode === 'follow') {
      process.stdout.write(JSON.stringify({pid: 43210, mode: 'follow', job: jobDir}) + '\n');
      return;
    }
    const config = JSON.parse(fs.readFileSync(path.join(jobDir, 'config.json'), 'utf8'));
    const state = {
      status: behavior.start_state,
      operation: 'create',
      machineId: (behavior.machines && behavior.machines[config.imagePreference]) || 'machinea1',
      region: behavior.region_sign,
      imageUuid: config.baseImageUuid || ('image-uuid-' + config.imagePreference),
      instanceUuid: 'inst-00001-abcdefgh',
      extraDataDiskGb: 0,
      quote: {gpuHourlyCny: 1.23, diskDailyCny: 0},
      secret: behavior.secret,
      power_state: 'shutdown',
    };
    fs.writeFileSync(path.join(jobDir, 'state.json'), JSON.stringify(state, null, 2) + '\n');
    process.stdout.write(JSON.stringify({pid: 43210, mode: 'buy', job: jobDir}) + '\n');
  }
  if (behavior.start_mode === 'timeout') {
    setTimeout(() => {}, 5000);
  } else if (Number(behavior.start_delay_ms) > 0) {
    setTimeout(completeStart, Number(behavior.start_delay_ms));
  } else {
    completeStart();
  }
} else if (command === 'status') {
  record({script: 'job', command, job: jobDir});
  if (behavior.status_mode === 'fail_secret') {
    process.stderr.write(behavior.secret + '\n');
    process.exit(1);
  }
  if (behavior.status_mode === 'timeout') {
    setTimeout(() => {}, 5000);
  } else {
  function completeStatus() {
    const config = JSON.parse(fs.readFileSync(path.join(jobDir, 'config.json'), 'utf8'));
    if (behavior.status_mode === 'mismatch') config.gpuCount = 2;
    let state = null;
    try { state = JSON.parse(fs.readFileSync(path.join(jobDir, 'state.json'), 'utf8')); } catch {}
    if (behavior.status_mode === 'pending') {
      state = state ? {...state, status: 'pending', instanceUuid: undefined} : {
        status: 'pending', operation: 'create', machineId: 'machinea1',
        region: behavior.region_sign, imageUuid: 'img-a-uuid', extraDataDiskGb: 0,
      };
    }
    if (behavior.status_mode === 'unknown_state') {
      state = {...state, status: behavior.secret};
    }
    process.stdout.write(JSON.stringify({config, state}, null, 2) + '\n');
  }
  if (Number(behavior.status_delay_ms) > 0) {
    setTimeout(completeStatus, Number(behavior.status_delay_ms));
  } else {
    completeStatus();
  }
  }
} else {
  process.stderr.write('unknown fake command\n');
  process.exit(2);
}
'''


_GRAB_MJS = r'''
import fs from 'node:fs';
import path from 'node:path';

const behaviorPath = __BEHAVIOR_PATH__;
const callsPath = __CALLS_PATH__;
const behavior = JSON.parse(fs.readFileSync(behaviorPath, 'utf8'));
const jobIndex = process.argv.indexOf('--job');
if (jobIndex < 0 || !process.argv[jobIndex + 1]) {
  process.stderr.write('missing job\n');
  process.exit(2);
}
const jobDir = path.resolve(process.argv[jobIndex + 1]);
const command = process.argv[2] || 'buy';
fs.appendFileSync(callsPath, JSON.stringify({script: 'grab', command, job: jobDir}) + '\n');

if (behavior.check_mode === 'timeout') {
  setTimeout(() => {}, 5000);
} else if (behavior.check_mode === 'fail_secret') {
  process.stdout.write(behavior.secret + '\n');
  process.stderr.write(behavior.secret + '\n');
  process.exit(1);
} else if (behavior.check_mode === 'overflow') {
  process.stdout.write('x'.repeat(70000));
} else if (behavior.check_mode === 'unavailable') {
  process.stdout.write('[2026/12/23 08:00:00 America/New_York] 只读检查：本次不提交租用。\n');
} else {
  const config = JSON.parse(fs.readFileSync(path.join(jobDir, 'config.json'), 'utf8'));
  const price = (behavior.prices && behavior.prices[config.imagePreference]) || '1.58';
  const label = (behavior.labels && behavior.labels[config.imagePreference]) || config.imagePreference;
  const machine = (behavior.machines && behavior.machines[config.imagePreference]) || 'machinea1';
  const prefix = '[2026/12/23 08:00:00 America/New_York] ';
  process.stdout.write(prefix + '只读检查：本次不提交租用。\n');
  process.stdout.write(prefix + '发现 ' + behavior.region_sign + '/' + machine + '：GPU ¥' + price + '/小时；镜像 ' + label + ' / CUDA ' + behavior.cuda + '。\n');
  process.stdout.write(prefix + '数据盘不额外扩容，下单扩容参数为0。\n');
}
'''


_LIB_MJS = r'''
import fs from 'node:fs';
import path from 'node:path';
import { open, readFile, rename, unlink } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';

const behaviorPath = __BEHAVIOR_PATH__;
const callsPath = __CALLS_PATH__;
export const GIB = 1024 ** 3;
export const SITE = 'https://www.autodl.com';
const REGION_URL = 'https://fe-config-backend.autodl.com/api/v1/autodl/region/tag';
const ENDPOINTS = Object.freeze({
  machines: '/api/v1/user/machine/list',
  images: '/api/v1/image/all',
  quote: '/api/v1/order/price/preview',
  create: '/api/v1/order/instance/create/payg',
});
function endpointPath(name) {
  const endpoint = ENDPOINTS[name];
  return activeApiSubUser ? endpoint.replace('/api/v1/', '/api/v1/sub_user/') : endpoint;
}

function record(entry) {
  fs.appendFileSync(callsPath, JSON.stringify(entry) + '\n');
}

function behavior() {
  return JSON.parse(fs.readFileSync(behaviorPath, 'utf8'));
}

function libBehavior() {
  return behavior().lib || {};
}

export class StopError extends Error {}
export class RetryError extends Error {
  constructor(message, delayMs = 0) { super(message); this.delayMs = delayMs; }
}

const cleanName = v => String(v ?? '').replace(/\s/g, '').toLowerCase();
const validNumber = v => typeof v === 'number' && Number.isFinite(v);
function requireTrue(value, message) { if (!value) throw new StopError(message); }

const delay = (ms, signal) => new Promise((resolve, reject) => {
  if (signal?.aborted) return reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
  let timer;
  const onAbort = () => {
    clearTimeout(timer);
    reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
  };
  timer = setTimeout(() => {
    signal?.removeEventListener('abort', onAbort);
    resolve();
  }, ms);
  signal?.addEventListener('abort', onAbort, { once: true });
});

function clone(value) { return JSON.parse(JSON.stringify(value)); }
function response(status, body, headers = {}) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: { get: name => headers[String(name).toLowerCase()] ?? null },
    async json() { if (body === undefined) throw new Error('no json'); return clone(body); },
  };
}

let activeMachineId = null;
let activeRegionName = '西北B区';
let activeQuery = null;
let activeApiSubUser = null;

async function applyHook(hook, signal) {
  if (!hook || typeof hook !== 'object') return;
  if (typeof hook.write_file === 'string' && hook.write_file) {
    fs.mkdirSync(path.dirname(hook.write_file), { recursive: true });
    let content = typeof hook.content === 'string' ? hook.content : '';
    if (typeof hook.append_text === 'string') {
      try { content = fs.readFileSync(hook.write_file, 'utf8') + hook.append_text; } catch {}
    }
    fs.writeFileSync(hook.write_file, content);
  }
  if (typeof hook.remove_file === 'string' && hook.remove_file) {
    try { fs.unlinkSync(hook.remove_file); } catch {}
  }
  if (Number(hook.delay_ms) > 0) await delay(Number(hook.delay_ms), hook.ignore_signal ? undefined : signal);
  if (hook.exit_code !== undefined) process.exit(Number(hook.exit_code));
}

globalThis.fetch = async (target, init = {}) => {
  const url = String(target);
  const method = String(init.method ?? 'GET').toUpperCase();
  const parsedBody = typeof init.body === 'string' ? JSON.parse(init.body) : null;
  const machineId = parsedBody?.machine_id ?? parsedBody?.price_info?.machine_id ?? null;
  record({
    script: 'lib', event: 'http', url, method, machine_id: machineId,
    auth_present: typeof init.headers?.Authorization === 'string' && init.headers.Authorization.length > 0,
    sub_user_arg: activeApiSubUser,
  });
  const b = behavior();
  const lb = b.lib || {};
  if (url === REGION_URL) {
    return response(200, {
      code: 'OK',
      data: [{ region_name: '西北B区', region_class: 'normal', region_sign: [b.region_sign || 'westb'] }],
    });
  }
  if (url === SITE + endpointPath('images')) {
    const leaf = (uuid, label) => ({ label_name: { uuid, label_name: label, cpu_arch: 'x86', chip_corp: 'nvidia', v: '11.8', is_desktop: false } });
    return response(200, {
      code: 'Success',
      data: [
        { label_name: 'img-a group', children: [leaf('img-a-uuid', 'img-a')] },
        { label_name: 'img-b group', children: [leaf('img-b-uuid', 'img-b')] },
      ],
    });
  }
  if (url === SITE + endpointPath('machines')) {
    if (lb.machines_empty) return response(200, { code: 'Success', data: { list: [], result_total: 0 } });
    const item = {
      machine_id: activeMachineId,
      gpu_name: activeQuery?.gpu_type_name?.[0] ?? 'vGPU-32GB',
      region_sign: b.region_sign || 'westb',
      region_name: activeRegionName,
      gpu_memory: 32 * GIB,
      gpu_idle_num: 1,
      on_line: 1,
      max_instance_num: 10,
      binding_instance_num: 0,
      max_instance_disk_size: 50 * GIB,
      max_data_disk_expand_size: 0,
      cpu_arch: 'x86',
      chip_corp: 'nvidia',
      highest_cuda_version: '12.2',
      secret: b.secret,
    };
    return response(200, { code: 'Success', data: { list: [item], result_total: 1 } });
  }
  if (url === SITE + endpointPath('quote')) {
    await applyHook(lb.on_quote, init.signal);
    const mills = Number((lb.quotes && lb.quotes[machineId]) ?? 1581);
    return response(200, {
      code: 'Success',
      data: {
        discount_list: [{ product_type: 'instance', type: 'member_discount', origin_price: mills, total_reduction: 0 }],
        data_disk_info: { data_disk_deal_daily_price: 0 },
        secret: b.secret,
      },
    });
  }
  if (url === SITE + endpointPath('create')) {
    await applyHook(lb.on_create, init.signal);
    const outcome = (lb.outcomes && lb.outcomes[machineId]) || 'success';
    const createdUuid = (lb.create_uuids && lb.create_uuids[machineId]) || lb.create_uuid || 'inst-00001-abcdefgh';
    if (outcome === 'pending') return response(200, { code: 'PendingReview', msg: b.secret });
    if (outcome === 'stock') return response(200, { code: 'MachineGpuNumUpdateFailed', msg: b.secret });
    if (outcome === 'http500') return response(500, { code: 'ServerError', msg: b.secret });
    if (outcome === 'http401') return response(401, { code: 'AuthorizeFailed', msg: b.secret });
    if (outcome === 'hang_respect') {
      await delay(5000, init.signal);
      return response(200, { code: 'Success', data: createdUuid });
    }
    if (outcome === 'hang_ignore') {
      await delay(5000, undefined);
      return response(200, { code: 'Success', data: createdUuid });
    }
    if (outcome === 'empty') return response(200, { code: 'UnknownState', msg: b.secret });
    return response(200, { code: 'Success', data: createdUuid });
  }
  throw new Error('offline unexpected endpoint');
};

export function validateConfig(c) {
  requireTrue(c && typeof c === 'object', 'config');
  requireTrue(c.operation === undefined || ['create', 'clone'].includes(c.operation), 'operation');
  requireTrue(typeof c.regionName === 'string' && c.regionName.trim().length > 0, 'regionName');
  requireTrue(typeof c.gpuModel === 'string' && c.gpuModel.trim().length > 0 && c.gpuCount === 1, 'gpu');
  requireTrue(Number.isInteger(c.extraDataDiskGb) && c.extraDataDiskGb >= 0 && c.extraDataDiskGb <= 500, 'disk');
  requireTrue(validNumber(c.maxGpuHourlyCny) && c.maxGpuHourlyCny > 0, 'cap');
  requireTrue(validNumber(c.maxDiskDailyCny) && c.maxDiskDailyCny >= 0 && (c.extraDataDiskGb > 0 || c.maxDiskDailyCny === 0), 'disk cap');
  for (const key of ['minGpuMemoryGb', 'minCpuCores', 'minMemoryGb']) {
    requireTrue(validNumber(c[key]) && c[key] >= 0, key);
  }
  requireTrue(c.minCpuCores === 0 && c.minMemoryGb === 0, 'cpu/memory');
  requireTrue(Array.isArray(c.machineIds) && c.machineIds.every(x => typeof x === 'string' && /^[a-z0-9]+$/.test(x)), 'machineIds');
  requireTrue(Number.isInteger(c.pollIntervalMs) && c.pollIntervalMs >= 1000, 'pollIntervalMs');
  for (const key of ['requestTimeoutMs', 'createTimeoutMs']) {
    requireTrue(Number.isInteger(c[key]) && c[key] >= 1000 && c[key] <= 120000, key);
  }
  requireTrue(typeof c.baseImageUuid === 'string' && typeof c.imagePreference === 'string', 'image');
  return c;
}

export function resolveRegions(body, c) {
  requireTrue(['OK', 'Success'].includes(body?.code) && Array.isArray(body.data), 'regions');
  const matches = body.data.filter(r => cleanName(r.region_name) === cleanName(c.regionName) && r.region_class === 'normal');
  requireTrue(matches.length === 1, 'region match');
  return [...new Set(matches[0].region_sign)];
}

export function machineQuery(c, regions, page = 1) {
  return {
    charge_type: 'payg', region_sign: '', region_sign_list: regions,
    gpu_type_name: [c.gpuModel], gpu_idle_num: 1, default_order: true,
    machine_tag_name: [], mount_net_disk: false, cpu_arch: [], chip_corp: [],
    page_index: page, page_size: 100,
  };
}

export function candidates(data, c, regions) {
  requireTrue(Array.isArray(data?.list), 'machine list');
  const good = [];
  for (const m of data.list) {
    if (!regions.includes(m.region_sign) || cleanName(m.gpu_name) !== cleanName(c.gpuModel)) continue;
    if (m.region_name && cleanName(m.region_name) !== cleanName(c.regionName)) continue;
    if (!validNumber(m.gpu_memory) || m.gpu_memory < c.minGpuMemoryGb * GIB) continue;
    if (c.machineIds.length && !c.machineIds.includes(m.machine_id)) continue;
    if (!validNumber(m.gpu_idle_num) || m.gpu_idle_num < 1 || !Number.isInteger(m.on_line) || [3, 4, 5, 6].includes(m.on_line)) continue;
    if (!validNumber(m.max_instance_num) || !validNumber(m.binding_instance_num) || m.max_instance_num <= m.binding_instance_num) continue;
    if (!validNumber(m.max_instance_disk_size) || m.max_instance_disk_size !== 50 * GIB) continue;
    if (!validNumber(m.max_data_disk_expand_size) || m.max_data_disk_expand_size < c.extraDataDiskGb * GIB) continue;
    if (m.rent_mode) {
      const match = /^(Base|Unit)(\d+)$/.exec(m.rent_mode);
      if (!match) continue;
      const unit = Number(match[2]);
      if (unit < 1 || (unit > 1 && m.gpu_idle_num >= unit)) continue;
    }
    if (typeof m.machine_id !== 'string' || !m.machine_id) continue;
    good.push(m);
  }
  return good;
}

export function flattenImages(data) {
  requireTrue(Array.isArray(data), 'images');
  const result = [];
  function walk(nodes, labels = []) {
    for (const n of nodes) {
      const label = n.label_name;
      if (Array.isArray(n.children)) walk(n.children, [...labels, typeof label === 'string' ? label : '']);
      else if (label && typeof label === 'object' && typeof label.uuid === 'string') result.push({ ...label, labels });
    }
  }
  walk(data);
  requireTrue(result.length > 0, 'images empty');
  return result;
}

export function cudaVersion(value) {
  if (typeof value !== 'string' && typeof value !== 'number') return NaN;
  const text = String(value).trim().replace(/^cuda\s*/i, '');
  const match = /^(\d{1,2})(?:\.(\d{1,2}))?$/.exec(text);
  if (match) return Number(match[1]) * 100 + Number(match[2] ?? 0);
  if (/^\d{3}$/.test(text)) return Number(text.slice(0, 2)) * 100 + Number(text[2]);
  return NaN;
}

export function selectImage(images, machine, c) {
  if (typeof machine.cpu_arch !== 'string' || !machine.cpu_arch || typeof machine.chip_corp !== 'string' || !machine.chip_corp) return null;
  const maxCuda = cudaVersion(machine.highest_cuda_version);
  const options = images.filter(i => {
    if (c.baseImageUuid && i.uuid !== c.baseImageUuid) return false;
    if (machine.cpu_arch && i.cpu_arch !== machine.cpu_arch) return false;
    if (machine.chip_corp && i.chip_corp !== machine.chip_corp) return false;
    if (i.is_desktop) return false;
    const cuda = cudaVersion(i.v);
    return Number.isFinite(cuda) && Number.isFinite(maxCuda) && cuda >= (cleanName(c.gpuModel) === 'vgpu-32gb' ? 1103 : 0) && cuda <= maxCuda;
  });
  const preferred = options.filter(i => i.labels.join(' ').toLowerCase().includes(c.imagePreference.toLowerCase()));
  return (preferred.length ? preferred : options).sort((a, b) => cudaVersion(a.v) - cudaVersion(b.v))[0] ?? null;
}

export function pricePayload(machineId, c) {
  return { charge_type: 'payg', coupon_id_list: [], duration: 1, expand_data_disk: c.extraDataDiskGb * GIB, machine_id: machineId, num: 1 };
}

export function readQuote(data) {
  requireTrue(Array.isArray(data?.discount_list), 'quote list');
  const rows = data.discount_list.filter(x => x.product_type === 'instance' && x.type === 'member_discount');
  requireTrue(rows.length === 1, 'quote row');
  const r = rows[0];
  requireTrue(validNumber(r.origin_price) && validNumber(r.total_reduction) && r.origin_price >= r.total_reduction && r.total_reduction >= 0, 'quote values');
  const diskDaily = data.data_disk_info?.data_disk_deal_daily_price;
  return { gpuHourlyCny: (r.origin_price - r.total_reduction) / 1000, diskDailyCny: validNumber(diskDaily) && diskDaily >= 0 ? diskDaily / 1000 : null };
}

export function createPayload(machineId, image, c, name) {
  return {
    instance_info: {
      machine_id: machineId, charge_type: 'payg', req_gpu_amount: 1,
      base_image_uuid: image.uuid, private_image_uuid: '', reproduction_uuid: '', cg_application_uuid: '',
      cg_application_info: { image_name: '', current_version_id: 0, current_version: '', image_id: 0 },
      instance_name: name, expand_data_disk: c.extraDataDiskGb * GIB, reproduction_id: 0,
    },
    price_info: pricePayload(machineId, c),
  };
}

export function isStockRejection(body) { return body?.code === 'MachineGpuNumUpdateFailed'; }
export function successData(body) { return body?.code === 'Success' && typeof body.data === 'string' && body.data ? body.data : null; }

export function createApi(token, c, { fetchImpl = globalThis.fetch, subUser = false } = {}) {
  requireTrue(typeof token === 'string' && token.trim().length > 0, 'token');
  const secret = token.trim();
  activeApiSubUser = subUser;
  async function call(endpoint, payload, { creation = false, publicRequest = false } = {}) {
    const forced = behavior().lib?.endpoint_mode;
    const endpointSubUser = forced === 'force_sub' ? true : (forced === 'force_main' ? false : subUser);
    const needsSubPrefix = endpointSubUser && /^\/api\/v1\/(?:instance(?:\/|\?|$)|order\/|user\/machine\/|machine\/|image\/)/.test(endpoint);
    const actualEndpoint = needsSubPrefix ? endpoint.replace('/api/v1/', '/api/v1/sub_user/') : endpoint;
    const target = publicRequest ? REGION_URL : SITE + actualEndpoint;
    let res;
    try {
      res = await fetchImpl(target, {
        method: payload === undefined ? 'GET' : 'POST',
        headers: publicRequest ? { Accept: 'application/json' } : {
          Authorization: secret, 'Content-Type': 'application/json', Accept: 'application/json',
        },
        body: payload === undefined ? undefined : JSON.stringify(payload),
        signal: AbortSignal.timeout(creation ? c.createTimeoutMs : c.requestTimeoutMs),
        redirect: 'error',
      });
    } catch {
      if (creation) throw new StopError('下单连接中断或超时，结果待核对。');
      throw new RetryError('读取接口网络中断。');
    }
    if ([401, 403].includes(res.status)) throw new StopError('认证失效');
    if (!res.ok) {
      if (creation) throw new StopError('下单 HTTP 失败');
      if (res.status === 429 || res.status >= 500) throw new RetryError('读取接口可重试失败');
      throw new StopError('读取接口失败');
    }
    let body;
    try { body = await res.json(); } catch { throw new StopError(creation ? '下单非 JSON' : '读取非 JSON'); }
    requireTrue(body && typeof body.code === 'string', '响应缺少 code');
    if (/AuthorizeFailed|Unauthorized|TokenExpired|TOLogin/i.test(body.code)) throw new StopError('令牌失效');
    if (creation) return { ...body, code: String(body.code) };
    if (!['Success', ...(publicRequest ? ['OK'] : [])].includes(body.code)) throw new StopError('接口返回错误');
    return body;
  }
  return {
    regions: () => call('', undefined, { publicRequest: true }),
    images: () => call(ENDPOINTS.images, { cpu_arch: [], chip_corp: [] }),
    machines: query => call(ENDPOINTS.machines, query),
    quote: payload => call(ENDPOINTS.quote, payload),
    create: payload => call(ENDPOINTS.create, payload, { creation: true }),
  };
}

export async function writeJsonAtomic(file, value) {
  const temporary = `${file}.${randomUUID()}.tmp`;
  const handle = await open(temporary, 'wx', 0o600);
  try { await handle.writeFile(JSON.stringify(value, null, 2) + '\n'); await handle.sync(); } finally { await handle.close(); }
  await rename(temporary, file);
  record({ script: 'lib', event: 'state_write', filename: path.basename(file), status: value?.status ?? null });
}

export async function readState(directory, filename = 'state.json') {
  try { return JSON.parse(await readFile(path.join(directory, filename), 'utf8')); }
  catch (e) { if (e.code === 'ENOENT') return null; throw new StopError('state 读取失败'); }
}

export async function acquireLock(directory) {
  record({ script: 'lib', event: 'lock', action: 'acquire' });
  const file = path.join(directory, 'run.lock');
  let handle;
  try { handle = await open(file, 'wx', 0o600); }
  catch (e) { if (e.code === 'EEXIST') throw new StopError('已有运行锁'); throw e; }
  await handle.writeFile(JSON.stringify({ pid: process.pid, createdAt: new Date().toISOString() }));
  await handle.close();
  return async () => {
    record({ script: 'lib', event: 'lock', action: 'release' });
    await unlink(file);
  };
}

export async function run({ c, api, loadState, saveState, log = () => {}, mode = 'buy', signal, sleep = delay, maxPolls = Infinity }) {
  validateConfig(c);
  const lb = libBehavior();
  if (lb.write_stderr) process.stderr.write(behavior().secret + '\n');
  record({
    script: 'lib', event: 'run', mode,
    max_polls: Number.isFinite(maxPolls) ? maxPolls : 'infinite',
    config: {
      machineIds: c.machineIds, maxGpuHourlyCny: c.maxGpuHourlyCny, maxDiskDailyCny: c.maxDiskDailyCny,
      gpuCount: c.gpuCount, extraDataDiskGb: c.extraDataDiskGb,
      imagePreference: c.imagePreference, baseImageUuid: c.baseImageUuid,
    },
  });
  if (Number(lb.run_delay_ms) > 0) await delay(Number(lb.run_delay_ms), signal);
  if (lb.exit_in_run !== undefined) process.exit(Number(lb.exit_in_run));
  const prior = await loadState();
  requireTrue(!prior || prior.status === 'rejected-stock', '已有订单状态');
  async function readInitially(action) {
    for (;;) {
      if (signal?.aborted) throw new StopError('已停止');
      try { return await action(); }
      catch (e) {
        if (!(e instanceof RetryError)) throw e;
        const ms = Math.max(e.delayMs, Math.min(60000, c.pollIntervalMs * 4));
        log('retry');
        await sleep(ms, signal);
      }
    }
  }
  activeMachineId = c.machineIds?.[0] ?? null;
  activeRegionName = c.regionName;
  const regions = resolveRegions(await readInitially(() => api.regions()), c);
  const images = flattenImages((await readInitially(() => api.images())).data);
  for (let poll = 1; poll <= maxPolls; poll++) {
    if (signal?.aborted) throw new StopError('已停止');
    let retryDelay = 0;
    try {
      const found = [];
      let scanned = 0;
      for (let page = 1; page <= 20; page++) {
        activeQuery = machineQuery(c, regions, page);
        const result = await api.machines(activeQuery);
        found.push(...candidates(result.data, c, regions));
        scanned += result.data.list.length;
        if (found.length || result.data.list.length === 0 || !validNumber(result.data.result_total) || scanned >= result.data.result_total) break;
      }
      if (found.length === 0) log('第1次：暂无匹配的空闲卡。');
      for (const machine of found) {
        const image = selectImage(images, machine, c);
        if (!image) { log('跳过不兼容镜像'); continue; }
        const quote = readQuote((await api.quote(pricePayload(machine.machine_id, c))).data);
        if (quote.gpuHourlyCny > c.maxGpuHourlyCny + 1e-9) { log('超过上限'); continue; }
        requireTrue(quote.diskDailyCny !== null, '平台未给出磁盘报价，暂停下单。');
        if (quote.diskDailyCny > c.maxDiskDailyCny + 1e-9) continue;
        if (c.extraDataDiskGb === 0) requireTrue(quote.diskDailyCny === 0, '未配置扩容却返回扩容费用');
        if (mode !== 'buy') return { status: 'checked', machineId: machine.machine_id, imageUuid: image.uuid, quote };
        if (signal?.aborted) throw new StopError('已停止');
        const attempt = randomUUID();
        const name = `autodl-new-${attempt.slice(0, 8)}`;
        const pending = {
          status: 'pending', operation: 'create', copyDataDisk: false, optimizeSparseFiles: false,
          attempt, name, machineId: machine.machine_id, region: machine.region_sign,
          imageUuid: image.uuid, extraDataDiskGb: c.extraDataDiskGb, quote,
          createdAt: new Date().toISOString(), secret: behavior().secret,
        };
        await saveState(pending);
        const body = await api.create(createPayload(machine.machine_id, image, c, name));
        if (lb.double_create) {
          await api.create(createPayload(machine.machine_id, image, c, `${name}-second`));
        }
        const uuid = successData(body);
        if (uuid) {
          const accepted = { ...pending, status: 'accepted', instanceUuid: uuid, acceptedAt: new Date().toISOString() };
          await saveState(accepted);
          log('模拟受理成功');
          return accepted;
        }
        if (isStockRejection(body)) {
          await saveState({ ...pending, status: 'rejected-stock', responseCode: body.code });
          break;
        }
        throw new StopError('下单状态待核对');
      }
      if (mode === 'check') return { status: 'checked' };
    } catch (e) {
      const current = await loadState();
      if (e instanceof RetryError && (!current || current.status === 'rejected-stock')) {
        retryDelay = Math.max(e.delayMs, c.pollIntervalMs * 2);
      } else throw e;
    }
    if (poll < maxPolls) await sleep(Math.max(retryDelay, c.pollIntervalMs), signal);
  }
  return { status: 'finished' };
}
'''


class FakeBundle:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.scripts = root / "fake scripts dir"
        self.behavior_path = root / "behavior.json"
        self.calls_path = root / "calls.jsonl"
        self.behavior = _empty_behavior()
        self.scripts.mkdir(parents=True)
        self.write_behavior()
        replacements = {
            "__BEHAVIOR_PATH__": json.dumps(str(self.behavior_path)),
            "__CALLS_PATH__": json.dumps(str(self.calls_path)),
        }
        for name, template in (("job.mjs", _JOB_MJS), ("grab.mjs", _GRAB_MJS), ("lib.mjs", _LIB_MJS)):
            source = template
            for token, value in replacements.items():
                source = source.replace(token, value)
            (self.scripts / name).write_text(source, encoding="utf-8")

    def write_behavior(self) -> None:
        self.behavior_path.write_text(json.dumps(self.behavior), encoding="utf-8")

    def configure(self, **changes: Any) -> None:
        self.behavior.update(changes)
        self.write_behavior()

    def configure_lib(self, **changes: Any) -> None:
        self.behavior.setdefault("lib", {}).update(changes)
        self.write_behavior()

    def calls(self) -> list[dict[str, Any]]:
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in self.calls_path.read_text(encoding="utf-8").splitlines() if line]


def _job(
    job_id: str = "job-a",
    *,
    image: str = "img-a",
    base_image_uuid: str = "img-a-uuid",
    duration_hours: int = 3,
    max_hourly_cents: int = 159,
    gpu_count: int = 1,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "experiment_spec_summary": f"synthetic experiment spec for {job_id}",
        "gpu_model": "vGPU-32GB",
        "region": "西北B区",
        "image": image,
        "base_image_uuid": base_image_uuid,
        "duration_hours": duration_hours,
        "max_hourly_cents": max_hourly_cents,
        "gpu_count": gpu_count,
    }


def _request(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": 1,
        "team_id": "team-r4",
        "batch_id": "batch-001",
        "jobs": [_job()],
    }
    value.update(overrides)
    return value


def _request_file(root: Path, payload: dict[str, Any], name: str = "request.json") -> Path:
    path = root / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run_cli(args: list[str], *, input_text: str | None = None, timeout: int = 15) -> tuple[int, dict[str, Any], str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    completed = subprocess.run(
        [sys.executable, str(BRIDGE_SCRIPT), *args],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        creationflags=creationflags,
        check=False,
    )
    lines = completed.stdout.splitlines()
    assert len(lines) == 1, f"expected exactly one JSON line, got {len(lines)} lines and stderr={completed.stderr!r}"
    return completed.returncode, json.loads(lines[0]), completed.stderr


def _valid_plan() -> dict[str, Any]:
    expires_ms = int(time.time() * 1000) + 600_000
    return {
        "schema_version": 1,
        "team_id": "team-r4",
        "batch_id": "batch-001",
        "job_id": "job-a",
        "authorization_id": "auth-1234567890abcdef12345678",
        "authorization_digest": "a" * 64,
        "quote_digest": "b" * 64,
        "machine_id": "machinea1",
        "region": "西北B区",
        "region_sign": "westb",
        "gpu_model": "vGPU-32GB",
        "image_preference": "img-a",
        "base_image_uuid": "img-a-uuid",
        "observed_image": "img-a",
        "observed_price_cny": "1.581",
        "observed_price_mills": 1581,
        "max_hourly_cents": 159,
        "duration_hours": 3,
        "max_total_cents": 477,
        "authorization_expires_epoch_ms": expires_ms,
        "quote_expires_epoch_ms": expires_ms,
        "deadline_epoch_ms": expires_ms,
        "created_at": "2026-12-23T00:00:00Z",
    }


def _run_adapter(
    tmp_path: Path,
    plan: dict[str, Any],
    *,
    scripts_dir: Path,
    job_dir: Path,
) -> tuple[int, dict[str, Any]]:
    plan_path = tmp_path / "direct-plan.json"
    raw = json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    plan_path.write_bytes(raw)
    completed = subprocess.run(
        [
            _node(),
            str(ADAPTER_SCRIPT),
            "--scripts-dir",
            str(scripts_dir),
            "--job-dir",
            str(job_dir),
            "--plan",
            str(plan_path),
            "--plan-digest",
            hashlib.sha256(raw).hexdigest(),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    lines = completed.stdout.splitlines()
    assert len(lines) == 1, f"adapter stdout={completed.stdout!r} stderr={completed.stderr!r}"
    return completed.returncode, json.loads(lines[0])


def _direct_job(
    tmp_path: Path,
    *,
    sub_user: bool = False,
) -> tuple[FakeBundle, dict[str, Any], Path]:
    fake = FakeBundle(tmp_path / "fake")
    plan = _valid_plan()
    if sub_user:
        plan["sub_user"] = True
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    config = {
        "operation": "create",
        "sourceInstanceUuid": "",
        "copyDataDisk": True,
        "optimizeSparseFiles": True,
        "regionName": plan["region"],
        "gpuModel": plan["gpu_model"],
        "gpuCount": 1,
        "maxGpuHourlyCny": plan["max_hourly_cents"] / 100,
        "maxDiskDailyCny": 0,
        "extraDataDiskGb": 0,
        "minGpuMemoryGb": 0,
        "minCpuCores": 0,
        "minMemoryGb": 0,
        "machineIds": [],
        "pollIntervalMs": 2000,
        "requestTimeoutMs": 15000,
        "createTimeoutMs": 30000,
        "imagePreference": plan["image_preference"],
        "baseImageUuid": plan["base_image_uuid"],
        "subUser": sub_user,
    }
    (job_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    (job_dir / "account.json").write_text(json.dumps({"subUser": sub_user}), encoding="utf-8")
    (job_dir / "auth.txt").write_text(SECRET + "\n", encoding="utf-8")
    return fake, plan, job_dir


def test_once_adapter_keeps_main_protocol_and_binds_sub_user_plan_to_exact_api(tmp_path: Path) -> None:
    for sub_user in (False, True):
        case_dir = tmp_path / ("sub-user" if sub_user else "main")
        case_dir.mkdir()
        fake, plan, job_dir = _direct_job(case_dir, sub_user=sub_user)
        assert set(plan) == (MAIN_PLAN_KEYS | {"sub_user"} if sub_user else MAIN_PLAN_KEYS)

        rc, result = _run_adapter(case_dir, plan, scripts_dir=fake.scripts, job_dir=job_dir)
        assert rc == 0 and result["ok"] is True
        assert result["outcome"] == "completed"
        assert result["paid_submission_attempted"] is True
        assert SECRET not in json.dumps(result, ensure_ascii=False)
        assert SECRET not in fake.calls_path.read_text(encoding="utf-8")

        http_calls = _lib_calls(fake, "http")
        expected_urls = SUB_USER_HTTP_URLS if sub_user else MAIN_HTTP_URLS
        assert [call["url"] for call in http_calls] == expected_urls
        assert all(call["sub_user_arg"] is sub_user for call in http_calls)
        posts = _create_http_calls(fake)
        assert len(posts) == 1
        assert posts[0]["method"] == "POST"
        assert posts[0]["url"] == expected_urls[-1]


@pytest.mark.parametrize("case", ["false", "integer", "string", "sub_extra", "main_extra"])
def test_once_adapter_rejects_malformed_or_unknown_plan_fields(tmp_path: Path, case: str) -> None:
    fake, plan, job_dir = _direct_job(tmp_path, sub_user=case != "main_extra")
    if case == "false":
        plan["sub_user"] = False
    elif case == "integer":
        plan["sub_user"] = 1
    elif case == "string":
        plan["sub_user"] = "true"
    else:
        plan["unexpected"] = True

    rc, result = _run_adapter(tmp_path, plan, scripts_dir=fake.scripts, job_dir=job_dir)
    assert rc == 3 and result["outcome"] == "blocked"
    assert result["error_code"] == "plan_invalid"
    assert result["paid_submission_attempted"] is False
    assert fake.calls() == []


def test_once_adapter_rejects_sub_job_when_plan_drops_sub_user(tmp_path: Path) -> None:
    fake, plan, job_dir = _direct_job(tmp_path, sub_user=True)
    plan.pop("sub_user")

    rc, result = _run_adapter(tmp_path, plan, scripts_dir=fake.scripts, job_dir=job_dir)
    assert rc == 3 and result["outcome"] == "blocked"
    assert result["error_code"] == "job_config_mismatch"
    assert result["paid_submission_attempted"] is False
    assert _create_http_calls(fake) == []
    assert _lib_calls(fake, "run") == []


@pytest.mark.parametrize(
    ("case", "expected_error"),
    [
        ("sub_config_false", "job_config_mismatch"),
        ("main_config_true", "job_config_mismatch"),
        ("sub_account_false", "job_account_mismatch"),
        ("main_account_true", "job_account_mismatch"),
        ("sub_account_missing", "job_account_unavailable"),
        ("sub_account_extra", "job_account_invalid"),
    ],
)
def test_once_adapter_rejects_cross_mode_or_missing_job_account_files(
    tmp_path: Path, case: str, expected_error: str
) -> None:
    sub_user = not case.startswith("main_")
    fake, plan, job_dir = _direct_job(tmp_path, sub_user=sub_user)
    config_path = job_dir / "config.json"
    account_path = job_dir / "account.json"
    if case == "sub_config_false":
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["subUser"] = False
        config_path.write_text(json.dumps(config), encoding="utf-8")
    elif case == "main_config_true":
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["subUser"] = True
        config_path.write_text(json.dumps(config), encoding="utf-8")
    elif case == "sub_account_false":
        account_path.write_text(json.dumps({"subUser": False}), encoding="utf-8")
    elif case == "main_account_true":
        account_path.write_text(json.dumps({"subUser": True}), encoding="utf-8")
    elif case == "sub_account_missing":
        account_path.unlink()
    else:
        account_path.write_text(json.dumps({"subUser": True, "extra": 1}), encoding="utf-8")

    rc, result = _run_adapter(tmp_path, plan, scripts_dir=fake.scripts, job_dir=job_dir)
    assert rc == 3 and result["outcome"] == "blocked"
    assert result["error_code"] == expected_error
    assert result["paid_submission_attempted"] is False
    assert _lib_calls(fake, "run") == []
    assert _create_http_calls(fake) == []


@pytest.mark.parametrize(("sub_user", "forced_endpoint"), [(True, "force_main"), (False, "force_sub")])
def test_once_adapter_rejects_cross_mode_endpoint_and_never_posts(
    tmp_path: Path, sub_user: bool, forced_endpoint: str
) -> None:
    fake, plan, job_dir = _direct_job(tmp_path, sub_user=sub_user)
    fake.configure_lib(endpoint_mode=forced_endpoint)

    rc, result = _run_adapter(tmp_path, plan, scripts_dir=fake.scripts, job_dir=job_dir)
    assert rc == 3 and result["outcome"] == "blocked"
    assert result["error_code"] == "unexpected_endpoint"
    assert result["paid_submission_attempted"] is False
    assert result["requires_manual_reconciliation"] is False
    assert _create_http_calls(fake) == []
    assert [call["url"] for call in _lib_calls(fake, "http")] == [PUBLIC_REGION_URL]


def _init(
    fake: FakeBundle,
    state_dir: Path,
    request_path: Path,
    *,
    timeout_seconds: int = 10,
    sub_user: bool = False,
) -> tuple[int, dict[str, Any]]:
    args = [
        "init",
        "--state-dir",
        str(state_dir),
        "--scripts-dir",
        str(fake.scripts),
        "--request",
        str(request_path),
        "--timeout-seconds",
        str(timeout_seconds),
    ]
    if sub_user:
        args.append("--sub-user")
    rc, payload, stderr = _run_cli(
        args
    )
    assert stderr == ""
    assert SECRET not in json.dumps(payload, ensure_ascii=False)
    return rc, payload


def _quote(
    fake: FakeBundle,
    state_dir: Path,
    request_path: Path,
    *,
    timeout_seconds: int = 10,
    quote_ttl_seconds: int = 600,
) -> tuple[int, dict[str, Any]]:
    rc, payload, stderr = _run_cli(
        [
            "quote",
            "--state-dir",
            str(state_dir),
            "--scripts-dir",
            str(fake.scripts),
            "--request",
            str(request_path),
            "--timeout-seconds",
            str(timeout_seconds),
            "--quote-ttl-seconds",
            str(quote_ttl_seconds),
        ]
    )
    assert stderr == ""
    assert SECRET not in json.dumps(payload, ensure_ascii=False)
    return rc, payload


def _init_and_quote(
    fake: FakeBundle,
    state_dir: Path,
    request_path: Path,
    *,
    timeout_seconds: int = 10,
    quote_ttl_seconds: int = 600,
    sub_user: bool = False,
) -> tuple[int, dict[str, Any]]:
    rc, initialized = _init(
        fake,
        state_dir,
        request_path,
        timeout_seconds=timeout_seconds,
        sub_user=sub_user,
    )
    assert rc == 0 and initialized["ok"] is True
    assert initialized["command"] == "init" and initialized["status"] == "initialized"
    return _quote(
        fake,
        state_dir,
        request_path,
        timeout_seconds=timeout_seconds,
        quote_ttl_seconds=quote_ttl_seconds,
    )


def _authorize(
    fake: FakeBundle,
    state_dir: Path,
    quote: dict[str, Any],
    *,
    ttl_seconds: int = 300,
    max_total_cents: int | None = None,
    acknowledge: bool = True,
) -> tuple[int, dict[str, Any]]:
    args = [
        "authorize",
        "--state-dir",
        str(state_dir),
        "--team-id",
        quote["team_id"],
        "--batch-id",
        quote["batch_id"],
        "--quote-digest",
        quote["quote_digest"],
        "--operator",
        "local-operator-01",
        "--max-total-cents",
        str(quote["max_total_cents"] if max_total_cents is None else max_total_cents),
        "--ttl-seconds",
        str(ttl_seconds),
    ]
    if acknowledge:
        args.append("--acknowledge-estimate-variance")
    rc, payload, stderr = _run_cli(
        args
    )
    assert stderr == ""
    return rc, payload


def _start(
    fake: FakeBundle,
    state_dir: Path,
    quote: dict[str, Any],
    *,
    timeout_seconds: int = 10,
    execute_approved: bool = False,
) -> tuple[int, dict[str, Any]]:
    args = [
        "start",
        "--state-dir",
        str(state_dir),
        "--scripts-dir",
        str(fake.scripts),
        "--team-id",
        quote["team_id"],
        "--batch-id",
        quote["batch_id"],
        "--quote-digest",
        quote["quote_digest"],
        "--timeout-seconds",
        str(timeout_seconds),
    ]
    if execute_approved:
        args.append("--execute-approved")
    rc, payload, stderr = _run_cli(args)
    assert stderr == ""
    assert SECRET not in json.dumps(payload, ensure_ascii=False)
    return rc, payload


def _write_job_auth(fake: FakeBundle, token: str = SECRET) -> None:
    for job_dir in _job_dirs(fake):
        (job_dir / "auth.txt").write_text(token, encoding="utf-8")


def _status(fake: FakeBundle, state_dir: Path, *, team_id: str = "team-r4", batch_id: str = "batch-001") -> tuple[int, dict[str, Any]]:
    rc, payload, stderr = _run_cli(
        [
            "status",
            "--state-dir",
            str(state_dir),
            "--scripts-dir",
            str(fake.scripts),
            "--team-id",
            team_id,
            "--batch-id",
            batch_id,
        ]
    )
    assert stderr == ""
    assert SECRET not in json.dumps(payload, ensure_ascii=False)
    return rc, payload


def _batch_key(team_id: str, batch_id: str) -> str:
    return hashlib.sha256(f"{team_id}\0{batch_id}".encode()).hexdigest()[:32]


def _job_dirs(fake: FakeBundle) -> list[Path]:
    return [Path(call["job"]) for call in fake.calls() if call["script"] == "job" and call["command"] == "init"]


def _assert_no_paid_submission(fake: FakeBundle) -> None:
    paid = [
        call
        for call in fake.calls()
        if (call.get("script"), call.get("command")) in {("job", "start"), ("grab", "buy")}
        or (call.get("script") == "lib" and call.get("event") == "run")
        or (call.get("script") == "lib" and call.get("event") == "http" and str(call.get("url", "")).endswith("/order/instance/create/payg"))
    ]
    assert not paid, f"unexpected paid submission attempt: {paid}"


def _assert_no_create_post(fake: FakeBundle) -> None:
    forbidden = [
        call
        for call in fake.calls()
        if (call.get("script"), call.get("command")) in {("job", "start"), ("grab", "buy")}
        or (call.get("script") == "lib" and call.get("event") == "http" and str(call.get("url", "")).endswith("/order/instance/create/payg"))
    ]
    assert not forbidden, f"unexpected create POST or background start: {forbidden}"


def _assert_no_background_start(fake: FakeBundle) -> None:
    forbidden = [call for call in fake.calls() if (call.get("script"), call.get("command")) in {("job", "start"), ("grab", "buy")}]
    assert not forbidden, f"background or legacy purchase path called: {forbidden}"


def _lib_calls(fake: FakeBundle, event: str) -> list[dict[str, Any]]:
    return [call for call in fake.calls() if call.get("script") == "lib" and call.get("event") == event]


def _create_http_calls(fake: FakeBundle) -> list[dict[str, Any]]:
    return [
        call
        for call in _lib_calls(fake, "http")
        if str(call.get("url", "")).endswith("/order/instance/create/payg")
    ]


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def test_quote_requires_init_and_init_is_idempotent(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path / "fake")
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request())

    rc, missing = _quote(fake, state_dir, request_path)
    assert rc != 0 and missing["error"]["code"] == "state_not_found"
    assert fake.calls() == []

    rc, initialized = _init(fake, state_dir, request_path)
    assert rc == 0 and initialized["ok"] is True
    assert initialized["status"] == "initialized"
    assert initialized["sub_user"] is False
    assert initialized["jobs"] == [
        {
            "team_id": "team-r4",
            "batch_id": "batch-001",
            "job_id": "job-a",
            "initialized": True,
            "status": "initialized",
        }
    ]
    assert [(call["script"], call["command"]) for call in fake.calls()] == [("job", "init")]

    rc, repeated = _init(fake, state_dir, request_path)
    assert rc == 0 and repeated["status"] == "initialized"
    assert len([call for call in fake.calls() if call["command"] == "init"]) == 1

    changed = _request()
    changed["jobs"][0]["experiment_spec_summary"] = "changed spec"
    rc, conflict = _init(fake, state_dir, _request_file(tmp_path, changed, "changed.json"))
    assert rc != 0 and conflict["error"]["code"] == "batch_identity_conflict"
    assert len(fake.calls()) == 1

    rc, quote = _quote(fake, state_dir, request_path)
    assert rc == 0 and quote["ok"] is True
    assert quote["sub_user"] is False
    assert [call["command"] for call in fake.calls()] == ["init", "check"]

    rc, after_quote = _init(fake, state_dir, request_path)
    assert rc == 0 and after_quote["status"] == "quoted"
    assert [call["command"] for call in fake.calls()] == ["init", "check"]


def test_init_quote_authorize_fail_closed_start_and_status_workflow(tmp_path: Path) -> None:
    _node()
    fake = FakeBundle(tmp_path / "fake root")
    state_dir = tmp_path / "state dir with spaces"
    jobs = [
        _job("job-a", image="img-a", base_image_uuid="img-a-uuid", duration_hours=3, max_hourly_cents=159),
        _job("job-b", image="img-b", base_image_uuid="img-b-uuid", duration_hours=2, max_hourly_cents=31),
    ]
    request_path = _request_file(tmp_path, _request(jobs=jobs))

    rc, initialized = _init(fake, state_dir, request_path)
    assert rc == 0 and initialized["ok"] is True
    assert initialized["status"] == "initialized"
    assert [item["job_id"] for item in initialized["jobs"]] == ["job-a", "job-b"]
    assert [(call["script"], call["command"]) for call in fake.calls()] == [
        ("job", "init"),
        ("job", "init"),
    ]

    rc, quote = _quote(fake, state_dir, request_path)
    assert rc == 0 and quote["ok"] is True
    assert quote["concurrency"] == 2
    assert quote["total_cents"] == 535
    assert quote["total_cny"] == "5.35"
    assert quote["estimated_total_cents"] == 535
    assert quote["max_total_cents"] == 539
    assert quote["max_total_cny"] == "5.39"
    assert quote["actual_charge_may_differ_from_estimate"] is True
    assert quote["paid_start_available"] is False
    assert quote["purchase_window_bounded"] is True
    assert len(quote["quote_digest"]) == 64
    by_id = {item["job_id"]: item for item in quote["jobs"]}
    assert by_id["job-a"]["estimated_cents_exact"] == "474.3"
    assert by_id["job-b"]["estimated_cents_exact"] == "60.2"
    assert by_id["job-a"]["max_hourly_cents"] == 159
    assert by_id["job-a"]["max_hourly_cny"] == "1.59"
    assert by_id["job-a"]["max_total_cents"] == 477
    assert by_id["job-b"]["max_hourly_cents"] == 31
    assert by_id["job-b"]["max_total_cents"] == 62
    assert by_id["job-a"]["image"]["base_image_uuid"] == "img-a-uuid"
    assert by_id["job-b"]["machine_id"] == "machineb2"

    calls = fake.calls()
    assert [(call["script"], call["command"]) for call in calls] == [
        ("job", "init"),
        ("job", "init"),
        ("grab", "check"),
        ("grab", "check"),
    ]
    init_calls = [call for call in calls if call["command"] == "init"]
    assert init_calls[0]["job"] != init_calls[1]["job"]
    for init_call in init_calls:
        config = init_call["config"]
        assert config["operation"] == "create"
        assert config["gpuCount"] == 1
        assert config["extraDataDiskGb"] == 0
        assert config["maxDiskDailyCny"] == 0
    assert not any(call["command"] in {"start", "status"} for call in calls)
    assert not list(state_dir.rglob("*.tmp"))

    rc, unacknowledged = _authorize(fake, state_dir, quote, acknowledge=False)
    assert rc != 0 and unacknowledged["error"]["code"] == "pricing_disclosure_not_acknowledged"
    rc, wrong_limit = _authorize(fake, state_dir, quote, max_total_cents=quote["total_cents"])
    assert rc != 0 and wrong_limit["error"]["code"] == "authorization_limit_mismatch"
    assert len(fake.calls()) == 4, "rejected authorizations must invoke no Node command"

    rc, authorized = _authorize(fake, state_dir, quote)
    assert rc == 0 and authorized["ok"] is True
    assert authorized["sub_user"] is False
    assert authorized["quote_digest"] == quote["quote_digest"]
    assert authorized["authorization_id"].startswith("auth-")
    assert authorized["max_total_cents"] == 539
    assert authorized["max_total_cny"] == "5.39"
    assert authorized["estimate_variance_acknowledged"] is True
    assert authorized["job_caps"] == [
        {"job_id": "job-a", "max_hourly_cents": 159, "duration_hours": 3, "max_total_cents": 477},
        {"job_id": "job-b", "max_hourly_cents": 31, "duration_hours": 2, "max_total_cents": 62},
    ]
    assert authorized["paid_start_available"] is True
    assert authorized["purchase_window_bounded"] is True
    assert len(fake.calls()) == 4, "authorization must be local and invoke no Node command"

    rc, started = _start(fake, state_dir, quote)
    assert rc == 3 and started["ok"] is False
    assert started["error"]["code"] == "paid_start_blocked"
    assert started["error"]["detail"] == "purchase_window_unbounded"
    assert started["paid_submission_attempted"] is False
    assert started["purchase_window_bounded"] is False
    assert started["verified_job_ids"] == ["job-a", "job-b"]
    assert started["batch"]["status"] == "authorized"
    assert started["batch"]["power_state_known"] is False
    assert [call["command"] for call in fake.calls()].count("status") == 2
    _assert_no_paid_submission(fake)

    rc, duplicate = _start(fake, state_dir, quote)
    assert rc == 3 and duplicate["error"]["code"] == "paid_start_blocked"
    _assert_no_paid_submission(fake)
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    auth_doc = json.loads((batch_dir / "authorization.json").read_text(encoding="utf-8"))
    assert auth_doc["authorization"]["status"] == "active"

    rc, status = _status(fake, state_dir)
    assert rc == 0 and status["ok"] is True
    assert status["status"] == "authorized"
    assert status["power_state_known"] is False
    assert status["requires_manual_reconciliation"] is False
    assert status["paid_start_available"] is True
    assert status["purchase_window_bounded"] is True
    assert len(status["jobs"]) == 2
    for item in status["jobs"]:
        assert item["team_id"] == "team-r4"
        assert item["batch_id"] == "batch-001"
        assert item["job_state"] == "none"
        assert item["instance_uuid"] is None
        assert item["power_state_known"] is False
    assert "shutdown" not in json.dumps(status, ensure_ascii=False).lower()


@pytest.mark.parametrize(
    "extra",
    [
        {"approved": True},
        {"authorization": "remote-self-approved"},
        {"command": "bash -c whoami"},
        {"path": "C:/outside"},
        {"token": "remote-secret"},
        {"extra_data_disk_gb": 10},
    ],
)
def test_request_rejects_remote_approval_commands_paths_credentials_and_expansion(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    fake = FakeBundle(tmp_path)
    job = _job()
    job.update(extra)
    request_path = _request_file(tmp_path, _request(jobs=[job]))
    rc, payload = _init(fake, tmp_path / "state", request_path)
    assert rc != 0 and payload["ok"] is False
    assert payload["error"]["code"] == "request_invalid"
    assert fake.calls() == []


def test_request_rejects_multi_gpu_duplicate_jobs_and_invalid_model(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    multi = _job(gpu_count=2)
    rc, payload = _init(fake, tmp_path / "state-a", _request_file(tmp_path, _request(jobs=[multi]), "multi.json"))
    assert rc != 0 and payload["error"]["code"] == "unsupported_gpu_count"

    duplicated = _request(jobs=[_job("same"), _job("same")])
    rc, payload = _init(fake, tmp_path / "state-b", _request_file(tmp_path, duplicated, "dup.json"))
    assert rc != 0 and payload["error"]["detail"] == "duplicate_job_id"

    malformed = _request()
    malformed["jobs"][0]["duration_hours"] = True
    rc, payload = _init(fake, tmp_path / "state-c", _request_file(tmp_path, malformed, "bad.json"))
    assert rc != 0 and payload["error"]["code"] == "request_invalid"
    assert fake.calls() == []


def test_account_mode_is_local_explicit_init_only_and_immutable(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path / "fake")
    request_path = _request_file(tmp_path, _request())

    rc, main = _init(fake, tmp_path / "main-state", request_path)
    assert rc == 0 and main["ok"] is True
    assert main["sub_user"] is False
    main_call = fake.calls()[-1]
    assert main_call["config"]["subUser"] is False
    main_job = Path(main_call["job"])
    assert json.loads((main_job / "account.json").read_text(encoding="utf-8")) == {"subUser": False}

    rc, switched = _init(
        fake,
        tmp_path / "main-state",
        request_path,
        sub_user=True,
    )
    assert rc != 0 and switched["error"]["code"] == "batch_identity_conflict"
    assert switched["error"]["detail"] == "batch_account_mode_immutable"
    assert len([call for call in fake.calls() if call.get("command") == "init"]) == 1

    rc, sub = _init(
        fake,
        tmp_path / "sub-state",
        request_path,
        sub_user=True,
    )
    assert rc == 0 and sub["ok"] is True
    assert sub["sub_user"] is True
    sub_call = fake.calls()[-1]
    assert sub_call["config"]["subUser"] is True
    sub_job = Path(sub_call["job"])
    assert json.loads((sub_job / "account.json").read_text(encoding="utf-8")) == {"subUser": True}

    rc, repeated = _init(
        fake,
        tmp_path / "sub-state",
        request_path,
        sub_user=True,
    )
    assert rc == 0 and repeated["sub_user"] is True
    rc, switched_back = _init(fake, tmp_path / "sub-state", request_path, sub_user=False)
    assert rc != 0 and switched_back["error"]["code"] == "batch_identity_conflict"
    assert switched_back["error"]["detail"] == "batch_account_mode_immutable"
    assert len([call for call in fake.calls() if call.get("command") == "init"]) == 2


@pytest.mark.parametrize(
    ("placement", "field"),
    [
        ("request", "sub_user"),
        ("job", "sub_user"),
        ("request", "subUser"),
        ("job", "subUser"),
    ],
)
def test_request_rejects_remote_account_mode(tmp_path: Path, placement: str, field: str) -> None:
    fake = FakeBundle(tmp_path / "fake")
    request = _request()
    if placement == "request":
        request[field] = True
    else:
        request["jobs"][0][field] = True
    rc, payload = _init(
        fake,
        tmp_path / "state",
        _request_file(tmp_path, request),
        sub_user=True,
    )
    assert rc != 0 and payload["error"]["code"] == "request_invalid"
    assert fake.calls() == []


@pytest.mark.parametrize(
    "behavior",
    [
        {"init_skip_account": True},
        {"init_account": {"subUser": False}},
        {"init_account": {"subUser": True, "extra": 1}},
        {"init_config_patch": {"subUser": False}},
    ],
)
def test_init_rejects_producer_account_or_config_mode_mismatch(
    tmp_path: Path, behavior: dict[str, Any]
) -> None:
    fake = FakeBundle(tmp_path / "fake")
    fake.configure(**behavior)
    rc, payload = _init(
        fake,
        tmp_path / "state",
        _request_file(tmp_path, _request()),
        sub_user=True,
    )
    assert rc == 3
    assert payload["error"]["code"] == "init_unverified"
    assert payload["error"]["detail"] == "job_directory_created_despite_failure"
    assert len([call for call in fake.calls() if call.get("command") == "init"]) == 1


def test_local_gates_recheck_account_and_config_mode_bindings(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path / "fake")
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request())
    rc, initialized = _init(fake, state_dir, request_path, sub_user=True)
    assert rc == 0 and initialized["sub_user"] is True
    job_dir = _job_dirs(fake)[0]
    config_path = job_dir / "config.json"
    account_path = job_dir / "account.json"
    original_config = config_path.read_text(encoding="utf-8")
    original_account = account_path.read_text(encoding="utf-8")

    account_path.write_text(json.dumps({"subUser": False}), encoding="utf-8")
    rc, rejected = _init(fake, state_dir, request_path, sub_user=True)
    assert rc != 0 and rejected["error"]["code"] == "job_account_mismatch"
    assert rejected["error"]["detail"] == "account_mode_mismatch"
    account_path.write_text(original_account, encoding="utf-8")

    changed_config = json.loads(original_config)
    changed_config["subUser"] = False
    config_path.write_text(json.dumps(changed_config), encoding="utf-8")
    rc, rejected = _init(fake, state_dir, request_path, sub_user=True)
    assert rc != 0 and rejected["error"]["code"] == "job_config_mismatch"
    config_path.write_text(original_config, encoding="utf-8")

    account_path.unlink()
    before = len(fake.calls())
    rc, rejected = _quote(fake, state_dir, request_path)
    assert rc != 0 and rejected["error"]["code"] == "job_account_mismatch"
    assert rejected["error"]["detail"] == "account_file_unavailable"
    assert len(fake.calls()) == before
    account_path.write_text(original_account, encoding="utf-8")

    config_path.write_text(json.dumps(changed_config), encoding="utf-8")
    before = len(fake.calls())
    rc, rejected = _quote(fake, state_dir, request_path)
    assert rc != 0 and rejected["error"]["code"] == "job_config_mismatch"
    assert len(fake.calls()) == before
    config_path.write_text(original_config, encoding="utf-8")

    rc, quote = _quote(fake, state_dir, request_path)
    assert rc == 0 and quote["sub_user"] is True

    account_path.write_text(json.dumps({"subUser": False}), encoding="utf-8")
    rc, rejected = _authorize(fake, state_dir, quote)
    assert rc != 0 and rejected["error"]["code"] == "job_account_mismatch"
    assert rejected["error"]["detail"] == "account_mode_mismatch"
    account_path.write_text(original_account, encoding="utf-8")

    config_path.write_text(json.dumps(changed_config), encoding="utf-8")
    rc, rejected = _authorize(fake, state_dir, quote)
    assert rc != 0 and rejected["error"]["code"] == "job_config_mismatch"
    config_path.write_text(original_config, encoding="utf-8")

    rc, authorized = _authorize(fake, state_dir, quote)
    assert rc == 0 and authorized["sub_user"] is True

    account_path.write_text(json.dumps({"subUser": False}), encoding="utf-8")
    rc, rejected = _start(fake, state_dir, quote)
    assert rc == 3 and rejected["error"]["code"] == "job_account_mismatch"
    _assert_no_paid_submission(fake)
    account_path.write_text(original_account, encoding="utf-8")

    account_path.unlink()
    rc, rejected = _start(fake, state_dir, quote)
    assert rc == 3 and rejected["error"]["code"] == "job_account_mismatch"
    assert rejected["error"]["detail"] == "account_file_unavailable"
    _assert_no_paid_submission(fake)
    account_path.write_text(original_account, encoding="utf-8")

    config_path.write_text(json.dumps(changed_config), encoding="utf-8")
    rc, rejected = _start(fake, state_dir, quote)
    assert rc == 3 and rejected["error"]["code"] == "job_config_mismatch"
    _assert_no_paid_submission(fake)


def test_quote_and_authorization_reject_account_mode_mismatch_or_missing_mode(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path / "fake")
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request())
    rc, initialized = _init(fake, state_dir, request_path, sub_user=True)
    assert rc == 0
    rc, quote = _quote(fake, state_dir, request_path)
    assert rc == 0 and quote["sub_user"] is True
    batch_dir = _batch_path(state_dir)
    state_path = batch_dir / "state.json"
    original_state = json.loads(state_path.read_text(encoding="utf-8"))
    original_quote = json.loads((batch_dir / "quotes" / f"{quote['quote_digest']}.json").read_text(encoding="utf-8"))

    def install_variant(mutate: Any) -> dict[str, Any]:
        document = copy.deepcopy(original_quote)
        mutate(document["quote"])
        digest = hashlib.sha256(_canonical(document["quote"]).encode("utf-8")).hexdigest()
        document["quote_digest"] = digest
        (batch_dir / "quotes" / f"{digest}.json").write_text(json.dumps(document), encoding="utf-8")
        state = copy.deepcopy(original_state)
        state["latest_quote_digest"] = digest
        for item in state["jobs"]:
            item["quote_digest"] = digest
        state_path.write_text(json.dumps(state), encoding="utf-8")
        variant = copy.deepcopy(quote)
        variant["quote_digest"] = digest
        return variant

    missing = install_variant(lambda value: value.pop("sub_user"))
    rc, rejected = _authorize(fake, state_dir, missing)
    assert rc != 0 and rejected["error"]["code"] == "quote_invalid"
    assert rejected["error"]["detail"] == "quote_account_missing"

    flipped = install_variant(lambda value: value.__setitem__("sub_user", False))
    rc, rejected = _authorize(fake, state_dir, flipped)
    assert rc != 0 and rejected["error"]["code"] == "quote_digest_mismatch"
    assert rejected["error"]["detail"] == "quote_account_mismatch"

    original_state.pop("sub_user")
    state_path.write_text(json.dumps(original_state), encoding="utf-8")
    rc, rejected = _status(fake, state_dir)
    assert rc != 0 and rejected["error"]["code"] == "state_invalid"
    assert rejected["error"]["detail"] == "state_schema_invalid"


def test_strict_bounded_json_rejects_oversize_duplicates_and_nonfinite(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    oversized = _request()
    oversized["jobs"][0]["experiment_spec_summary"] = "x" * 70_000
    oversized_path = tmp_path / "oversized.json"
    oversized_path.write_text(json.dumps(oversized), encoding="utf-8")
    rc, payload = _init(fake, state_dir, oversized_path)
    assert rc != 0 and payload["error"]["detail"] == "json_too_large"

    duplicate_path = tmp_path / "duplicate.json"
    duplicate_path.write_text(
        '{"schema_version":1,"team_id":"team-r4","team_id":"team-r4","batch_id":"batch-001","jobs":[]}',
        encoding="utf-8",
    )
    rc, payload = _init(fake, state_dir, duplicate_path)
    assert rc != 0 and payload["error"]["detail"] == "duplicate_json_key"

    rc, payload, stderr = _run_cli(
        [
            "init",
            "--state-dir",
            str(state_dir),
            "--scripts-dir",
            str(fake.scripts),
            "--request",
            "-",
        ],
        input_text='{"schema_version":NaN,"team_id":"t","batch_id":"b","jobs":[]}',
    )
    assert rc != 0 and payload["error"]["detail"] == "non_finite_number" and stderr == ""
    assert fake.calls() == []


def test_start_requires_separate_local_authorization_and_rejects_wrong_digest(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, rejected = _start(fake, state_dir, quote)
    assert rc != 0 and rejected["error"]["code"] == "approval_required"
    _assert_no_paid_submission(fake)

    wrong = copy.deepcopy(quote)
    wrong["quote_digest"] = "0" * 64
    rc, rejected = _authorize(fake, state_dir, wrong)
    assert rc != 0 and rejected["error"]["code"] == "quote_digest_mismatch"
    _assert_no_paid_submission(fake)


def test_quote_change_invalidates_approval_and_tampered_quote_is_rejected(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    request = _request(jobs=[_job(duration_hours=1, max_hourly_cents=200)])
    request_path = _request_file(tmp_path, request)
    rc, initialized = _init(fake, state_dir, request_path)
    assert rc == 0 and initialized["ok"] is True
    rc, first = _quote(fake, state_dir, request_path)
    assert rc == 0
    rc, authorized = _authorize(fake, state_dir, first)
    assert rc == 0 and authorized["ok"] is True

    fake.configure(prices={"img-a": "1.590"})
    rc, second = _quote(fake, state_dir, request_path)
    assert rc == 0 and second["quote_digest"] != first["quote_digest"]
    assert second["total_cents"] == 159
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    auth_doc = json.loads((batch_dir / "authorization.json").read_text(encoding="utf-8"))
    assert auth_doc["authorization"]["status"] == "superseded"

    rc, old_start = _start(fake, state_dir, first)
    assert rc != 0 and old_start["error"]["code"] == "approval_required"
    rc, unapproved = _start(fake, state_dir, second)
    assert rc != 0 and unapproved["error"]["code"] == "approval_required"
    _assert_no_paid_submission(fake)

    rc, authorized_second = _authorize(fake, state_dir, second)
    assert rc == 0
    quote_path = batch_dir / "quotes" / f"{second['quote_digest']}.json"
    quote_doc = json.loads(quote_path.read_text(encoding="utf-8"))
    quote_doc["quote"]["total_cents"] = 1
    quote_path.write_text(json.dumps(quote_doc), encoding="utf-8")
    rc, tampered = _start(fake, state_dir, second)
    assert rc != 0 and tampered["error"]["code"] == "quote_digest_mismatch"
    _assert_no_paid_submission(fake)


def test_expired_authorization_is_rejected_without_starting(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    auth_path = batch_dir / "authorization.json"
    envelope = json.loads(auth_path.read_text(encoding="utf-8"))
    envelope["authorization"]["expires_at"] = "2000-01-01T00:00:00Z"
    envelope["authorization_digest"] = hashlib.sha256(
        _canonical(envelope["authorization"]).encode("utf-8")
    ).hexdigest()
    auth_path.write_text(json.dumps(envelope), encoding="utf-8")
    state_path = batch_dir / "state.json"
    state_doc = json.loads(state_path.read_text(encoding="utf-8"))
    state_doc["active_authorization_digest"] = envelope["authorization_digest"]
    state_path.write_text(json.dumps(state_doc), encoding="utf-8")

    rc, rejected = _start(fake, state_dir, quote)
    assert rc != 0 and rejected["error"]["code"] == "authorization_expired"
    _assert_no_paid_submission(fake)
    updated = json.loads(auth_path.read_text(encoding="utf-8"))
    assert updated["authorization"]["status"] == "expired"


def test_quote_failures_are_redacted_and_resume_without_reinitializing(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request())
    rc, initialized = _init(fake, state_dir, request_path)
    assert rc == 0 and initialized["ok"] is True
    fake.configure(check_mode="fail_secret")
    rc, failed = _quote(fake, state_dir, request_path)
    assert rc != 0 and failed["error"]["code"] == "quote_failed"
    assert SECRET not in json.dumps(failed, ensure_ascii=False)

    fake.configure(check_mode="overflow")
    rc, overflow = _quote(fake, state_dir, request_path)
    assert rc != 0 and overflow["error"]["code"] == "subprocess_output_too_large"
    assert SECRET not in json.dumps(overflow, ensure_ascii=False)

    fake.configure(check_mode="ok")
    rc, recovered = _quote(fake, state_dir, request_path)
    assert rc == 0 and recovered["ok"] is True
    assert len([call for call in fake.calls() if call["command"] == "init"]) == 1
    assert len([call for call in fake.calls() if call["command"] == "check"]) == 3


def test_start_preflight_rejects_tampered_config_without_node_start(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    job_dir = _job_dirs(fake)[0]
    config_path = job_dir / "config.json"
    original = json.loads(config_path.read_text(encoding="utf-8"))
    mutations = [
        ("max_gpu_hourly", lambda c: c.__setitem__("maxGpuHourlyCny", 9.99)),
        ("max_disk_daily", lambda c: c.__setitem__("maxDiskDailyCny", 1)),
        ("extra_disk", lambda c: c.__setitem__("extraDataDiskGb", 10)),
        ("gpu_count", lambda c: c.__setitem__("gpuCount", 2)),
        ("operation", lambda c: c.__setitem__("operation", "clone")),
        ("source_instance", lambda c: c.__setitem__("sourceInstanceUuid", "aaaaaaaaaa-bbbbbbbb")),
        ("sub_user", lambda c: c.__setitem__("subUser", True)),
        ("image_preference", lambda c: c.__setitem__("imagePreference", "img-b")),
        ("base_image", lambda c: c.__setitem__("baseImageUuid", "img-b-uuid")),
        ("region", lambda c: c.__setitem__("regionName", "华东")),
        ("gpu_model", lambda c: c.__setitem__("gpuModel", "RTX-4090")),
        ("min_gpu_memory", lambda c: c.__setitem__("minGpuMemoryGb", 24)),
        ("machine_ids", lambda c: c.__setitem__("machineIds", ["other"])),
        ("copy_disk", lambda c: c.__setitem__("copyDataDisk", False)),
        ("poll_interval", lambda c: c.__setitem__("pollIntervalMs", 1000)),
        ("hidden_financial_field", lambda c: c.__setitem__("hiddenFee", 1)),
    ]
    for name, mutate in mutations:
        changed = copy.deepcopy(original)
        mutate(changed)
        config_path.write_text(json.dumps(changed), encoding="utf-8")
        rc, rejected = _start(fake, state_dir, quote)
        assert rc == 3 and rejected["error"]["code"] == "job_config_mismatch", name
        assert rejected["error"]["detail"] == "current_job_config_differs_from_approved_spec"
        assert rejected["job_id"] == "job-a"
        _assert_no_paid_submission(fake)


def test_start_preflight_validates_every_job_config(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    jobs = [_job("job-a"), _job("job-b")]
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request(jobs=jobs)))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    job_dirs = _job_dirs(fake)
    second_config_path = job_dirs[1] / "config.json"
    second_config = json.loads(second_config_path.read_text(encoding="utf-8"))
    second_config["maxGpuHourlyCny"] = 9.99
    second_config_path.write_text(json.dumps(second_config), encoding="utf-8")

    rc, rejected = _start(fake, state_dir, quote)
    assert rc == 3 and rejected["error"]["code"] == "job_config_mismatch"
    assert rejected["error"]["detail"] == "current_job_config_differs_from_approved_spec"
    assert rejected["job_id"] == "job-b"
    status_calls = [call for call in fake.calls() if call["command"] == "status"]
    assert [call["job"] for call in status_calls] == [str(job_dirs[0]), str(job_dirs[1])]
    _assert_no_paid_submission(fake)


def test_start_preflight_rejects_existing_order_state_for_manual_reconciliation(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    job_dir = _job_dirs(fake)[0]
    state_path = job_dir / "state.json"
    base_state = {
        "operation": "create",
        "machineId": "machinea1",
        "region": "westb",
        "imageUuid": "img-a-uuid",
        "extraDataDiskGb": 0,
        "quote": {"gpuHourlyCny": 1.23, "diskDailyCny": 0},
    }
    for order_state in ("pending", "accepted", "confirmed", "rejected-stock"):
        doc = dict(base_state, status=order_state)
        if order_state in {"accepted", "confirmed"}:
            doc["instanceUuid"] = "inst-00001-abcdefgh"
        state_path.write_text(json.dumps(doc), encoding="utf-8")
        rc, rejected = _start(fake, state_dir, quote)
        assert rc == 3 and rejected["error"]["code"] == "manual_reconciliation_required", order_state
        assert rejected["error"]["detail"] == "existing_order_state"
        assert rejected["job_state"] == order_state
        assert rejected["error"]["next_action"] == "inspect_autodl_console_and_local_job_state_manually"
        _assert_no_paid_submission(fake)


def test_start_preflight_failures_are_redacted_and_never_start(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0

    fake.configure(status_mode="fail_secret")
    rc, failed = _start(fake, state_dir, quote)
    assert rc == 3 and failed["error"]["code"] == "job_preflight_failed"
    assert failed["error"]["detail"] == "status_command_failed"
    assert SECRET not in json.dumps(failed, ensure_ascii=False)
    _assert_no_paid_submission(fake)

    fake.configure(status_mode="timeout")
    rc, timed_out = _start(fake, state_dir, quote, timeout_seconds=1)
    assert rc == 3 and timed_out["error"]["code"] == "job_preflight_failed"
    assert timed_out["error"]["detail"] == "subprocess_timeout"
    assert SECRET not in json.dumps(timed_out, ensure_ascii=False)
    _assert_no_paid_submission(fake)

    job_dir = _job_dirs(fake)[0]
    (job_dir / "state.json").write_text(
        json.dumps({"status": SECRET, "operation": "create", "extraDataDiskGb": 0}), encoding="utf-8"
    )
    fake.configure(status_mode="ok")
    rc, unknown = _start(fake, state_dir, quote)
    assert rc == 3 and unknown["error"]["code"] == "manual_reconciliation_required"
    assert SECRET not in json.dumps(unknown, ensure_ascii=False)
    assert "shutdown" not in json.dumps(unknown, ensure_ascii=False).lower()
    _assert_no_paid_submission(fake)


def test_start_rechecks_expiry_between_job_preflights(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    jobs = [_job("job-a"), _job("job-b")]
    rc, quote = _init_and_quote(
        fake,
        state_dir,
        _request_file(tmp_path, _request(jobs=jobs)),
        quote_ttl_seconds=60,
    )
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote, ttl_seconds=2)
    assert rc == 0
    fake.configure(status_delay_ms=2200)

    rc, expired = _start(fake, state_dir, quote, timeout_seconds=10)
    assert rc != 0 and expired["error"]["code"] == "authorization_expired"
    status_calls = [call for call in fake.calls() if call["command"] == "status"]
    assert len(status_calls) == 1
    assert status_calls[0]["job"] == str(_job_dirs(fake)[0])
    _assert_no_paid_submission(fake)
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    auth_doc = json.loads((batch_dir / "authorization.json").read_text(encoding="utf-8"))
    assert auth_doc["authorization"]["status"] == "expired"


def test_concurrent_authorize_has_single_winner(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    args = [
        sys.executable,
        str(BRIDGE_SCRIPT),
        "authorize",
        "--state-dir",
        str(state_dir),
        "--team-id",
        "team-r4",
        "--batch-id",
        "batch-001",
        "--quote-digest",
        quote["quote_digest"],
        "--operator",
        "local-operator-01",
        "--max-total-cents",
        str(quote["max_total_cents"]),
        "--acknowledge-estimate-variance",
        "--ttl-seconds",
        "300",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    processes = [
        subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        for _ in range(2)
    ]
    results = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=15)
        assert stderr == ""
        results.append((process.returncode, json.loads(stdout.strip())))
    winners = [payload for rc_value, payload in results if rc_value == 0 and payload.get("ok") is True]
    losers = [payload for rc_value, payload in results if rc_value != 0]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0]["error"]["code"] == "authorization_already_exists"
    _assert_no_paid_submission(fake)


def test_concurrent_start_attempts_fail_closed_without_node_start(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    fake.configure(status_delay_ms=300)
    args = [
        sys.executable,
        str(BRIDGE_SCRIPT),
        "start",
        "--state-dir",
        str(state_dir),
        "--scripts-dir",
        str(fake.scripts),
        "--team-id",
        "team-r4",
        "--batch-id",
        "batch-001",
        "--quote-digest",
        quote["quote_digest"],
        "--timeout-seconds",
        "10",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    processes = [
        subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        for _ in range(2)
    ]
    results = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=15)
        assert stderr == ""
        results.append((process.returncode, json.loads(stdout.strip())))
    for rc_value, payload in results:
        assert rc_value == 3 and payload["error"]["code"] == "paid_start_blocked"
        assert payload["paid_submission_attempted"] is False
    _assert_no_paid_submission(fake)


@pytest.mark.parametrize(
    ("bridge_status", "error_code", "detail"),
    [
        ("starting", "manual_reconciliation_required", "start_already_attempted"),
        ("started", "start_duplicate_rejected", "start_already_completed"),
    ],
)
def test_start_rejects_persisted_inflight_or_completed_attempt(
    tmp_path: Path, bridge_status: str, error_code: str, detail: str
) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    state_path = state_dir / "batches" / _batch_key("team-r4", "batch-001") / "state.json"
    state_doc = json.loads(state_path.read_text(encoding="utf-8"))
    state_doc["status"] = bridge_status
    state_path.write_text(json.dumps(state_doc), encoding="utf-8")

    rc, rejected = _start(fake, state_dir, quote)
    assert rc != 0 and rejected["error"]["code"] == error_code
    assert rejected["error"]["detail"] == detail
    assert [call["command"] for call in fake.calls()] == ["init", "check"]
    _assert_no_paid_submission(fake)


def test_authorization_ttl_cannot_outlive_quote(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(
        fake,
        state_dir,
        _request_file(tmp_path, _request()),
        quote_ttl_seconds=10,
    )
    assert rc == 0

    rc, rejected = _authorize(fake, state_dir, quote, ttl_seconds=11)
    assert rc != 0 and rejected["error"]["code"] == "authorization_ttl_exceeds_quote"
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    assert not (batch_dir / "authorization.json").exists()
    _assert_no_paid_submission(fake)


def test_status_unknown_bridge_state_requires_manual_reconciliation(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    batch_dir = state_dir / "batches" / _batch_key("team-r4", "batch-001")
    state_path = batch_dir / "state.json"
    state_doc = json.loads(state_path.read_text(encoding="utf-8"))
    state_doc["status"] = "unknown"
    state_doc["jobs"][0]["status"] = "unknown"
    state_doc["jobs"][0]["error_code"] = "manual_reconciliation_required"
    state_path.write_text(json.dumps(state_doc), encoding="utf-8")

    rc, status = _status(fake, state_dir)
    assert rc == 0 and status["ok"] is True
    assert status["status"] == "unknown"
    assert status["requires_manual_reconciliation"] is True
    assert status["next_action"] == "manual_reconcile"
    assert status["power_state_known"] is False
    assert status["jobs"][0]["bridge_status"] == "unknown"
    assert status["jobs"][0]["requires_manual_reconciliation"] is True
    assert status["jobs"][0]["error_code"] == "bridge_submission_uncertain"
    assert "shutdown" not in json.dumps(status, ensure_ascii=False).lower()

    rc, blocked = _start(fake, state_dir, quote)
    assert rc != 0 and blocked["error"]["code"] == "manual_reconciliation_required"
    _assert_no_paid_submission(fake)


def test_status_allowlist_rejects_mismatch_and_child_failure_without_leaking(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    state_dir = tmp_path / "state"
    rc, quote = _init_and_quote(fake, state_dir, _request_file(tmp_path, _request()))
    assert rc == 0
    rc, _ = _authorize(fake, state_dir, quote)
    assert rc == 0
    job_dir = _job_dirs(fake)[0]
    (job_dir / "state.json").write_text(
        json.dumps(
            {
                "status": "confirmed",
                "operation": "create",
                "machineId": "machinea1",
                "region": "westb",
                "imageUuid": "img-a-uuid",
                "instanceUuid": "inst-00001-abcdefgh",
                "extraDataDiskGb": 0,
                "quote": {"gpuHourlyCny": 1.23, "diskDailyCny": 0},
                "secret": SECRET,
                "power_state": "shutdown",
            }
        ),
        encoding="utf-8",
    )

    rc, observed = _status(fake, state_dir)
    assert rc == 0 and observed["ok"] is True
    assert observed["power_state_known"] is False
    assert observed["jobs"][0]["verification"] == "verified"
    assert observed["jobs"][0]["job_state"] == "confirmed"
    assert observed["jobs"][0]["instance_uuid"] == "inst-00001-abcdefgh"
    assert observed["jobs"][0]["requires_manual_reconciliation"] is False
    assert SECRET not in json.dumps(observed, ensure_ascii=False)
    assert "shutdown" not in json.dumps(observed, ensure_ascii=False).lower()

    fake.configure(status_mode="mismatch")
    rc, mismatch = _status(fake, state_dir)
    assert rc == 0 and mismatch["ok"] is True
    assert mismatch["jobs"][0]["verification"] == "config_mismatch"
    assert mismatch["jobs"][0]["instance_uuid"] is None
    assert mismatch["jobs"][0]["requires_manual_reconciliation"] is True
    assert SECRET not in json.dumps(mismatch, ensure_ascii=False)

    fake.configure(status_mode="fail_secret")
    rc, failed = _status(fake, state_dir)
    assert rc == 0 and failed["ok"] is True
    assert failed["jobs"][0]["verification"] == "unavailable"
    assert failed["jobs"][0]["error_code"] == "status_failed"
    assert failed["jobs"][0]["requires_manual_reconciliation"] is True
    assert SECRET not in json.dumps(failed, ensure_ascii=False)
    assert "shutdown" not in json.dumps(failed, ensure_ascii=False).lower()

    fake.configure(status_mode="unknown_state")
    rc, unknown = _status(fake, state_dir)
    assert rc == 0 and unknown["ok"] is True
    assert unknown["jobs"][0]["verification"] == "unavailable"
    assert unknown["jobs"][0]["job_state"] == "unknown"
    assert unknown["jobs"][0]["requires_manual_reconciliation"] is True
    assert SECRET not in json.dumps(unknown, ensure_ascii=False)


def test_quote_unavailable_and_hourly_cap_exceeded_are_rejected(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path)
    capped = _request(jobs=[_job(image="img-b", base_image_uuid="img-b-uuid", duration_hours=1, max_hourly_cents=30)])
    capped_path = _request_file(tmp_path, capped, "capped.json")
    rc, initialized = _init(fake, tmp_path / "state-cap", capped_path)
    assert rc == 0 and initialized["ok"] is True
    rc, over = _quote(fake, tmp_path / "state-cap", capped_path)
    assert rc != 0 and over["error"]["code"] == "hourly_cap_exceeded"
    _assert_no_paid_submission(fake)

    fake.configure(check_mode="unavailable")
    normal_path = _request_file(tmp_path, _request(), "normal.json")
    rc, initialized = _init(fake, tmp_path / "state-unavailable", normal_path)
    assert rc == 0 and initialized["ok"] is True
    rc, unavailable = _quote(fake, tmp_path / "state-unavailable", normal_path)
    assert rc != 0 and unavailable["error"]["code"] == "quote_unavailable"
    _assert_no_paid_submission(fake)


def _batch_path(state_dir: Path, team_id: str = "team-r4", batch_id: str = "batch-001") -> Path:
    return state_dir / "batches" / _batch_key(team_id, batch_id)


def _plan_path(state_dir: Path, job_id: str = "job-a") -> Path:
    return _batch_path(state_dir) / "attempts" / f"{hashlib.sha256(job_id.encode()).hexdigest()[:24]}.json"


def _paid_setup(
    tmp_path: Path,
    *,
    jobs: list[dict[str, Any]] | None = None,
    auth_ttl_seconds: int = 300,
    sub_user: bool = False,
) -> tuple[FakeBundle, Path, dict[str, Any], Path]:
    fake = FakeBundle(tmp_path / "fake")
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request(jobs=jobs or [_job()]))
    rc, quote = _init_and_quote(fake, state_dir, request_path, sub_user=sub_user)
    assert rc == 0
    _write_job_auth(fake)
    rc, authorized = _authorize(fake, state_dir, quote, ttl_seconds=auth_ttl_seconds)
    assert rc == 0 and authorized["paid_start_available"] is True
    return fake, state_dir, quote, request_path


def _start_args(
    fake: FakeBundle,
    state_dir: Path,
    quote: dict[str, Any],
    *,
    timeout_seconds: int = 10,
    execute_approved: bool = True,
) -> list[str]:
    args = [
        sys.executable,
        str(BRIDGE_SCRIPT),
        "start",
        "--state-dir",
        str(state_dir),
        "--scripts-dir",
        str(fake.scripts),
        "--team-id",
        quote["team_id"],
        "--batch-id",
        quote["batch_id"],
        "--quote-digest",
        quote["quote_digest"],
        "--timeout-seconds",
        str(timeout_seconds),
    ]
    if execute_approved:
        args.append("--execute-approved")
    return args


def test_execute_approved_single_foreground_purchase_completes_and_persists(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    job_dir = _job_dirs(fake)[0]
    original_config = (job_dir / "config.json").read_text(encoding="utf-8")
    fake.configure_lib(write_stderr=True)

    rc, started = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 0 and started["ok"] is True
    assert started["command"] == "start" and started["status"] == "started"
    assert started["sub_user"] is False
    assert started["paid_start_available"] is False
    assert started["purchase_window_bounded"] is True
    assert started["max_polls"] == 1
    assert started["paid_submission_attempted"] is True
    assert started["requires_manual_reconciliation"] is False
    assert started["power_state_known"] is False
    assert started["automatic_shutdown"] is False
    assert started["duration_is_estimate"] is True
    assert len(started["jobs"]) == 1
    job = started["jobs"][0]
    assert job["job_id"] == "job-a"
    assert job["outcome"] == "completed"
    assert job["order_state"] == "accepted"
    assert job["instance_uuid"] == "inst-00001-abcdefgh"
    assert job["paid_submission_attempted"] is True
    assert job["requires_manual_reconciliation"] is False
    assert job["duration_hours"] == 3
    assert job["duration_is_estimate"] is True
    assert job["automatic_shutdown"] is False
    assert SECRET not in json.dumps(started, ensure_ascii=False)

    calls = fake.calls()
    _assert_no_background_start(fake)
    runs = _lib_calls(fake, "run")
    assert len(runs) == 1
    assert runs[0]["mode"] == "buy" and runs[0]["max_polls"] == 1
    assert runs[0]["config"]["machineIds"] == ["machinea1"]
    assert runs[0]["config"]["gpuCount"] == 1
    assert runs[0]["config"]["extraDataDiskGb"] == 0
    assert runs[0]["config"]["maxDiskDailyCny"] == 0
    assert runs[0]["config"]["maxGpuHourlyCny"] == 1.59
    posts = _create_http_calls(fake)
    assert len(posts) == 1
    assert posts[0]["method"] == "POST"
    assert posts[0]["machine_id"] == "machinea1"
    assert posts[0]["auth_present"] is True
    http_calls = _lib_calls(fake, "http")
    assert [call["url"] for call in http_calls] == MAIN_HTTP_URLS
    assert all(call["sub_user_arg"] is False for call in http_calls)
    pending_writes = [
        index
        for index, call in enumerate(calls)
        if call.get("script") == "lib" and call.get("event") == "state_write" and call.get("status") == "pending"
    ]
    accepted_writes = [
        index
        for index, call in enumerate(calls)
        if call.get("script") == "lib" and call.get("event") == "state_write" and call.get("status") == "accepted"
    ]
    create_index = calls.index(posts[0])
    assert len(pending_writes) == 1 and pending_writes[0] < create_index
    assert len(accepted_writes) == 1 and accepted_writes[0] > create_index
    locks = [call for call in _lib_calls(fake, "lock")]
    assert [lock["action"] for lock in locks] == ["acquire", "release"]
    assert not (job_dir / "run.lock").exists()
    assert SECRET not in fake.calls_path.read_text(encoding="utf-8")

    plan_doc = json.loads(_plan_path(state_dir).read_text(encoding="utf-8"))
    assert "sub_user" not in plan_doc
    assert set(plan_doc) == MAIN_PLAN_KEYS
    assert plan_doc["job_id"] == "job-a"
    assert plan_doc["machine_id"] == "machinea1"
    assert plan_doc["base_image_uuid"] == "img-a-uuid"
    assert plan_doc["observed_price_cny"] == "1.581"
    assert plan_doc["observed_price_mills"] == 1581
    assert plan_doc["max_hourly_cents"] == 159
    assert plan_doc["duration_hours"] == 3
    assert plan_doc["max_total_cents"] == 477
    assert plan_doc["deadline_epoch_ms"] <= plan_doc["authorization_expires_epoch_ms"]
    assert plan_doc["deadline_epoch_ms"] <= plan_doc["quote_expires_epoch_ms"]
    assert (job_dir / "config.json").read_text(encoding="utf-8") == original_config
    assert json.loads(original_config)["machineIds"] == []

    batch_dir = _batch_path(state_dir)
    state_doc = json.loads((batch_dir / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "started"
    assert state_doc["jobs"][0]["status"] == "started"
    assert state_doc["jobs"][0]["pid"] is None
    auth_doc = json.loads((batch_dir / "authorization.json").read_text(encoding="utf-8"))
    assert auth_doc["authorization"]["status"] == "consumed"
    assert json.loads((job_dir / "state.json").read_text(encoding="utf-8"))["status"] == "accepted"

    rc, status = _status(fake, state_dir)
    assert rc == 0 and status["ok"] is True
    assert status["status"] == "started"
    assert status["paid_start_available"] is False
    assert status["purchase_window_bounded"] is True
    assert status["requires_manual_reconciliation"] is False
    assert status["jobs"][0]["job_state"] == "accepted"
    assert status["jobs"][0]["instance_uuid"] == "inst-00001-abcdefgh"
    assert status["jobs"][0]["monitor_pid"] is None
    assert status["power_state_known"] is False
    assert "shutdown" not in json.dumps(status, ensure_ascii=False).lower()
    assert SECRET not in json.dumps(status, ensure_ascii=False)

    before_duplicate = len(fake.calls())
    rc, duplicate = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and duplicate["error"]["code"] == "start_duplicate_rejected"
    assert len(fake.calls()) == before_duplicate
    assert len(_lib_calls(fake, "run")) == 1


def test_execute_approved_sub_user_single_purchase_uses_only_sub_user_api(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path, sub_user=True)
    assert quote["sub_user"] is True
    job_dir = _job_dirs(fake)[0]
    assert json.loads((job_dir / "config.json").read_text(encoding="utf-8"))["subUser"] is True
    assert json.loads((job_dir / "account.json").read_text(encoding="utf-8")) == {"subUser": True}

    rc, started = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 0 and started["ok"] is True
    assert started["sub_user"] is True
    assert started["paid_submission_attempted"] is True
    assert started["jobs"][0]["outcome"] == "completed"
    assert started["jobs"][0]["order_state"] == "accepted"
    assert SECRET not in json.dumps(started, ensure_ascii=False)

    _assert_no_background_start(fake)
    http_calls = _lib_calls(fake, "http")
    assert [call["url"] for call in http_calls] == SUB_USER_HTTP_URLS
    assert [call["method"] for call in http_calls] == ["GET", "POST", "POST", "POST", "POST"]
    assert all(call["sub_user_arg"] is True for call in http_calls)
    assert len(_create_http_calls(fake)) == 1
    assert _create_http_calls(fake)[0]["url"].endswith("/api/v1/sub_user/order/instance/create/payg")
    assert not any(
        "/api/v1/sub_user/" not in call["url"] and call["url"] != PUBLIC_REGION_URL
        for call in http_calls
    )

    plan_doc = json.loads(_plan_path(state_dir).read_text(encoding="utf-8"))
    assert set(plan_doc) == MAIN_PLAN_KEYS | {"sub_user"}
    assert plan_doc["sub_user"] is True
    batch_dir = _batch_path(state_dir)
    quote_doc = json.loads(
        (batch_dir / "quotes" / f"{quote['quote_digest']}.json").read_text(encoding="utf-8")
    )
    assert quote_doc["quote"]["sub_user"] is True
    state_doc = json.loads((batch_dir / "state.json").read_text(encoding="utf-8"))
    assert state_doc["sub_user"] is True

    rc, status = _status(fake, state_dir)
    assert rc == 0 and status["ok"] is True and status["sub_user"] is True
    assert status["jobs"][0]["job_state"] == "accepted"
    assert status["requires_manual_reconciliation"] is False

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "start_duplicate_rejected"
    assert len(fake.calls()) == before_retry
    assert len(_create_http_calls(fake)) == 1


def test_execute_approved_multi_job_uses_independent_single_card_jobs(tmp_path: Path) -> None:
    jobs = [
        _job("job-a"),
        _job("job-b", image="img-b", base_image_uuid="img-b-uuid", duration_hours=2, max_hourly_cents=31),
    ]
    fake, state_dir, quote, _ = _paid_setup(tmp_path, jobs=jobs)
    fake.configure_lib(
        create_uuids={"machinea1": "inst-00001-aaaaaaaa", "machineb2": "inst-00002-bbbbbbbb"}
    )

    rc, started = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 0 and started["ok"] is True
    assert started["paid_submission_attempted"] is True
    assert len(started["jobs"]) == 2
    by_id = {item["job_id"]: item for item in started["jobs"]}
    assert by_id["job-a"]["outcome"] == "completed"
    assert by_id["job-b"]["outcome"] == "completed"
    assert by_id["job-a"]["instance_uuid"] == "inst-00001-aaaaaaaa"
    assert by_id["job-b"]["instance_uuid"] == "inst-00002-bbbbbbbb"
    assert by_id["job-a"]["automatic_shutdown"] is False
    assert by_id["job-b"]["automatic_shutdown"] is False

    runs = _lib_calls(fake, "run")
    assert len(runs) == 2
    assert all(run["mode"] == "buy" and run["max_polls"] == 1 for run in runs)
    assert sorted(run["config"]["machineIds"][0] for run in runs) == ["machinea1", "machineb2"]
    assert all(
        run["config"]["gpuCount"] == 1
        and run["config"]["extraDataDiskGb"] == 0
        and run["config"]["maxDiskDailyCny"] == 0
        for run in runs
    )
    posts = _create_http_calls(fake)
    assert len(posts) == 2
    assert sorted(post["machine_id"] for post in posts) == ["machinea1", "machineb2"]
    assert all(post["auth_present"] is True for post in posts)
    _assert_no_background_start(fake)

    state_doc = json.loads((_batch_path(state_dir) / "state.json").read_text(encoding="utf-8"))
    assert [job["status"] for job in state_doc["jobs"]] == ["started", "started"]
    assert state_doc["jobs"][0]["job_key"] != state_doc["jobs"][1]["job_key"]
    rc, status = _status(fake, state_dir)
    assert rc == 0 and status["ok"] is True
    status_by_id = {item["job_id"]: item for item in status["jobs"]}
    assert status_by_id["job-a"]["instance_uuid"] == "inst-00001-aaaaaaaa"
    assert status_by_id["job-b"]["instance_uuid"] == "inst-00002-bbbbbbbb"
    assert all(item["power_state_known"] is False for item in status["jobs"])


def test_execute_approved_requires_authorization_and_rejects_tampered_authorization(tmp_path: Path) -> None:
    fake = FakeBundle(tmp_path / "fake")
    state_dir = tmp_path / "state"
    request_path = _request_file(tmp_path, _request())
    rc, quote = _init_and_quote(fake, state_dir, request_path)
    assert rc == 0

    rc, unapproved = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and unapproved["error"]["code"] == "approval_required"
    _assert_no_paid_submission(fake)

    _write_job_auth(fake)
    rc, authorized = _authorize(fake, state_dir, quote)
    assert rc == 0 and authorized["ok"] is True
    rc, default_blocked = _start(fake, state_dir, quote, execute_approved=False)
    assert rc == 3 and default_blocked["error"]["code"] == "paid_start_blocked"
    assert default_blocked["paid_submission_attempted"] is False
    _assert_no_paid_submission(fake)

    auth_path = _batch_path(state_dir) / "authorization.json"
    envelope = json.loads(auth_path.read_text(encoding="utf-8"))
    envelope["authorization"]["max_total_cents"] = 1
    auth_path.write_text(json.dumps(envelope), encoding="utf-8")
    rc, tampered = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and tampered["error"]["code"] == "authorization_invalid"
    assert tampered["error"]["detail"] == "authorization_digest_mismatch"
    _assert_no_paid_submission(fake)


@pytest.mark.parametrize(
    ("case", "expected_error"),
    [
        ("price_changed", "price_changed"),
        ("price_above_cap", "price_above_approved_cap"),
        ("config_changed", "job_config_changed"),
        ("account_changed", "job_account_changed"),
        ("account_missing", "job_account_unavailable"),
        ("plan_changed", "plan_digest_mismatch"),
        ("auth_changed", "job_auth_changed"),
        ("revoked", "revocation_requested"),
        ("stop_before_start", "stop_request_present"),
    ],
)
@pytest.mark.parametrize("sub_user", [False, True], ids=["main", "sub_user"])
def test_execute_approved_final_post_guards_block_tampering_and_markers(
    tmp_path: Path, case: str, expected_error: str, sub_user: bool
) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path, sub_user=sub_user)
    assert quote["sub_user"] is sub_user
    job_dir = _job_dirs(fake)[0]
    batch_dir = _batch_path(state_dir)
    plan_path = _plan_path(state_dir)

    if case == "price_changed":
        fake.configure_lib(quotes={"machinea1": 1582, "machineb2": 301})
    elif case == "price_above_cap":
        fake.configure_lib(quotes={"machinea1": 2000, "machineb2": 301})
    elif case == "config_changed":
        changed = json.loads((job_dir / "config.json").read_text(encoding="utf-8"))
        changed["maxGpuHourlyCny"] = 9.99
        fake.configure_lib(
            on_quote={"write_file": str(job_dir / "config.json"), "content": json.dumps(changed)}
        )
    elif case == "account_changed":
        fake.configure_lib(
            on_quote={
                "write_file": str(job_dir / "account.json"),
                "content": json.dumps({"subUser": not sub_user}),
            }
        )
    elif case == "account_missing":
        fake.configure_lib(on_quote={"remove_file": str(job_dir / "account.json")})
    elif case == "plan_changed":
        fake.configure_lib(on_quote={"write_file": str(plan_path), "append_text": " "})
    elif case == "auth_changed":
        fake.configure_lib(
            on_quote={"write_file": str(job_dir / "auth.txt"), "content": "changed-local-token"}
        )
    elif case == "revoked":
        fake.configure_lib(
            on_quote={"write_file": str(batch_dir / "revoke.request"), "content": "revoke"}
        )
    elif case == "stop_before_start":
        (job_dir / "stop.request").write_text("stop", encoding="utf-8")

    rc, blocked = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and blocked["ok"] is False
    assert blocked["error"]["code"] == "manual_reconciliation_required"
    assert blocked["requires_manual_reconciliation"] is True
    assert blocked["paid_submission_attempted"] is False
    assert blocked["jobs"][0]["outcome"] == "blocked"
    assert blocked["jobs"][0]["error_code"] == expected_error
    assert blocked["jobs"][0]["paid_submission_attempted"] is False
    assert SECRET not in json.dumps(blocked, ensure_ascii=False)
    _assert_no_create_post(fake)
    _assert_no_background_start(fake)
    assert len(_create_http_calls(fake)) == 0
    if case == "stop_before_start":
        assert _lib_calls(fake, "run") == []
    else:
        assert len(_lib_calls(fake, "run")) == 1
    if case not in {"stop_before_start", "price_above_cap"}:
        assert json.loads((job_dir / "state.json").read_text(encoding="utf-8"))["status"] == "pending"

    state_doc = json.loads((batch_dir / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "unknown"
    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry


@pytest.mark.parametrize(
    ("outcome", "expected_outcome", "expected_error", "expected_order_state"),
    [
        ("pending", "pending", "paid_submission_pending", "pending"),
        ("http500", "pending", "paid_submission_pending", "pending"),
        ("empty", "pending", "paid_submission_pending", "pending"),
        ("stock", "rejected_stock", "stock_rejected", "rejected-stock"),
    ],
)
def test_execute_approved_submission_failures_are_never_replayed(
    tmp_path: Path,
    outcome: str,
    expected_outcome: str,
    expected_error: str,
    expected_order_state: str,
) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    fake.configure_lib(outcomes={"machinea1": outcome})
    job_dir = _job_dirs(fake)[0]

    rc, failed = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and failed["ok"] is False
    assert failed["error"]["code"] == "manual_reconciliation_required"
    assert failed["error"]["detail"] == "one_or_more_jobs_not_completed"
    assert failed["requires_manual_reconciliation"] is True
    assert failed["paid_submission_attempted"] is True
    assert failed["jobs"][0]["outcome"] == expected_outcome
    assert failed["jobs"][0]["order_state"] == expected_order_state
    assert failed["jobs"][0]["error_code"] == expected_error
    assert failed["jobs"][0]["paid_submission_attempted"] is True
    assert SECRET not in json.dumps(failed, ensure_ascii=False)
    _assert_no_background_start(fake)
    assert len(_create_http_calls(fake)) == 1
    assert json.loads((job_dir / "state.json").read_text(encoding="utf-8"))["status"] == expected_order_state
    state_doc = json.loads((_batch_path(state_dir) / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "unknown"
    assert state_doc["jobs"][0]["status"] == ("unknown" if expected_outcome == "pending" else "blocked")
    auth_doc = json.loads((_batch_path(state_dir) / "authorization.json").read_text(encoding="utf-8"))
    assert auth_doc["authorization"]["status"] == "consumed"

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert retry["error"]["detail"] == "start_already_attempted"
    assert len(fake.calls()) == before_retry
    assert len(_lib_calls(fake, "run")) == 1
    assert len(_create_http_calls(fake)) == 1


def test_execute_approved_hard_timeout_is_uncertain_and_never_replayed(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    fake.configure_lib(outcomes={"machinea1": "hang_ignore"})
    job_dir = _job_dirs(fake)[0]

    rc, failed = _start(fake, state_dir, quote, timeout_seconds=1, execute_approved=True)
    assert rc == 3 and failed["ok"] is False
    assert failed["error"]["code"] == "manual_reconciliation_required"
    assert failed["requires_manual_reconciliation"] is True
    assert failed["paid_submission_attempted"] is None
    assert failed["jobs"][0]["outcome"] == "unknown"
    assert failed["jobs"][0]["error_code"] == "adapter_timeout"
    assert failed["jobs"][0]["paid_submission_attempted"] is None
    assert failed["jobs"][0]["requires_manual_reconciliation"] is True
    assert SECRET not in json.dumps(failed, ensure_ascii=False)
    _assert_no_background_start(fake)
    assert len(_create_http_calls(fake)) == 1
    assert json.loads((job_dir / "state.json").read_text(encoding="utf-8"))["status"] == "pending"
    state_doc = json.loads((_batch_path(state_dir) / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "unknown"
    assert state_doc["jobs"][0]["status"] == "unknown"
    assert state_doc["jobs"][0]["error_code"] == "adapter_timeout"

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert retry["error"]["detail"] == "start_already_attempted"
    assert len(fake.calls()) == before_retry


def test_execute_approved_child_crash_requires_reconciliation_after_restart(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    fake.configure_lib(on_create={"exit_code": 42})

    rc, crashed = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and crashed["error"]["code"] == "manual_reconciliation_required"
    assert crashed["paid_submission_attempted"] is None
    assert crashed["jobs"][0]["outcome"] == "unknown"
    assert crashed["jobs"][0]["error_code"] == "adapter_failed"
    assert crashed["jobs"][0]["requires_manual_reconciliation"] is True
    assert len(_create_http_calls(fake)) == 1
    state_doc = json.loads((_batch_path(state_dir) / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "unknown"
    assert json.loads((_job_dirs(fake)[0] / "state.json").read_text(encoding="utf-8"))["status"] == "pending"

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry


@pytest.mark.parametrize("sub_user", [False, True], ids=["main", "sub_user"])
def test_execute_approved_second_create_post_is_blocked(tmp_path: Path, sub_user: bool) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path, sub_user=sub_user)
    fake.configure_lib(double_create=True)
    job_dir = _job_dirs(fake)[0]

    rc, blocked = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and blocked["ok"] is False
    assert blocked["error"]["code"] == "manual_reconciliation_required"
    assert blocked["paid_submission_attempted"] is True
    assert blocked["jobs"][0]["outcome"] == "unknown"
    assert blocked["jobs"][0]["error_code"] == "duplicate_post_blocked"
    assert blocked["jobs"][0]["requires_manual_reconciliation"] is True
    _assert_no_background_start(fake)
    assert len(_create_http_calls(fake)) == 1
    expected_suffix = (
        "/api/v1/sub_user/order/instance/create/payg" if sub_user else "/api/v1/order/instance/create/payg"
    )
    assert _create_http_calls(fake)[0]["url"].endswith(expected_suffix)
    assert json.loads((job_dir / "state.json").read_text(encoding="utf-8"))["status"] == "pending"

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry


def test_execute_approved_concurrent_start_has_single_winner(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    fake.configure_lib(run_delay_ms=600)
    args = _start_args(fake, state_dir, quote, execute_approved=True)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    processes = [
        subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        for _ in range(2)
    ]
    results = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=15)
        assert stderr == ""
        results.append((process.returncode, json.loads(stdout.strip())))
    winners = [payload for rc_value, payload in results if rc_value == 0]
    losers = [(rc_value, payload) for rc_value, payload in results if rc_value != 0]
    assert len(winners) == 1 and winners[0]["status"] == "started"
    assert len(losers) == 1
    loser_rc, loser = losers[0]
    assert loser_rc != 0
    assert loser["error"]["code"] in {"manual_reconciliation_required", "start_duplicate_rejected"}
    assert len(_lib_calls(fake, "run")) == 1
    assert len(_create_http_calls(fake)) == 1
    _assert_no_background_start(fake)
    for _, payload in results:
        assert SECRET not in json.dumps(payload, ensure_ascii=False)


def test_execute_approved_partial_batch_marks_unknown_and_never_replays(tmp_path: Path) -> None:
    jobs = [
        _job("job-a"),
        _job("job-b", image="img-b", base_image_uuid="img-b-uuid", duration_hours=2, max_hourly_cents=31),
    ]
    fake, state_dir, quote, _ = _paid_setup(tmp_path, jobs=jobs)
    fake.configure_lib(
        outcomes={"machinea1": "success", "machineb2": "pending"},
        create_uuids={"machinea1": "inst-00001-aaaaaaaa", "machineb2": "inst-00002-bbbbbbbb"},
    )

    rc, partial = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and partial["ok"] is False
    assert partial["error"]["code"] == "manual_reconciliation_required"
    assert partial["requires_manual_reconciliation"] is True
    assert partial["paid_submission_attempted"] is True
    by_id = {item["job_id"]: item for item in partial["jobs"]}
    assert by_id["job-a"]["outcome"] == "completed"
    assert by_id["job-a"]["order_state"] == "accepted"
    assert by_id["job-a"]["instance_uuid"] == "inst-00001-aaaaaaaa"
    assert by_id["job-b"]["outcome"] == "pending"
    assert by_id["job-b"]["order_state"] == "pending"
    assert by_id["job-b"]["error_code"] == "paid_submission_pending"
    assert len(_create_http_calls(fake)) == 2
    _assert_no_background_start(fake)

    state_doc = json.loads((_batch_path(state_dir) / "state.json").read_text(encoding="utf-8"))
    assert state_doc["status"] == "unknown"
    assert [job["status"] for job in state_doc["jobs"]] == ["started", "unknown"]
    assert state_doc["jobs"][0]["error_code"] == ""
    assert state_doc["jobs"][1]["error_code"] == "paid_submission_pending"

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry
    assert len(_lib_calls(fake, "run")) == 2


def test_execute_approved_no_matching_offer_consumes_attempt_without_post(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path)
    fake.configure_lib(machines_empty=True)

    rc, finished = _start(fake, state_dir, quote, execute_approved=True)
    assert rc == 3 and finished["ok"] is False
    assert finished["error"]["code"] == "manual_reconciliation_required"
    assert finished["requires_manual_reconciliation"] is True
    assert finished["paid_submission_attempted"] is False
    assert finished["jobs"][0]["outcome"] == "no_purchase"
    assert finished["jobs"][0]["error_code"] == "no_matching_offer"
    assert finished["jobs"][0]["paid_submission_attempted"] is False
    assert finished["jobs"][0]["requires_manual_reconciliation"] is False
    _assert_no_create_post(fake)
    assert len(_lib_calls(fake, "run")) == 1
    assert len(_create_http_calls(fake)) == 0

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry


def test_execute_approved_rechecks_expiry_before_final_post(tmp_path: Path) -> None:
    fake, state_dir, quote, _ = _paid_setup(tmp_path, auth_ttl_seconds=3)
    fake.configure_lib(on_quote={"delay_ms": 3400, "ignore_signal": True})
    job_dir = _job_dirs(fake)[0]

    rc, expired = _start(fake, state_dir, quote, timeout_seconds=10, execute_approved=True)
    assert rc == 3 and expired["ok"] is False
    assert expired["error"]["code"] == "manual_reconciliation_required"
    assert expired["requires_manual_reconciliation"] is True
    assert expired["paid_submission_attempted"] is False
    assert expired["jobs"][0]["outcome"] == "blocked"
    assert expired["jobs"][0]["error_code"] == "authorization_expired"
    assert expired["jobs"][0]["paid_submission_attempted"] is False
    assert len(_create_http_calls(fake)) == 0
    _assert_no_create_post(fake)
    _assert_no_background_start(fake)
    assert not (job_dir / "state.json").exists()

    before_retry = len(fake.calls())
    rc, retry = _start(fake, state_dir, quote, execute_approved=True)
    assert rc != 0 and retry["error"]["code"] == "manual_reconciliation_required"
    assert len(fake.calls()) == before_retry
