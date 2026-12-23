#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { lstat, readFile, realpath } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const COMMANDS = new Set(['status', 'arm', 'stop']);
const REQUIRED_OPTIONS = new Set(['--adapter-dir', '--runtime-dir', '--binding', '--order']);
const MAX_BINDING_BYTES = 64 * 1024;
const MAX_ORDER_BYTES = 256 * 1024;
const MAX_ADAPTER_BYTES = 5 * 1024 * 1024;
const HEX64 = /^[0-9a-f]{64}$/;
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;
const SAFE_TOKEN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const SAFE_REGION = /^[A-Za-z0-9_-]{1,40}$/;
const INSTANCE_UUID = /^[a-z0-9]{8,24}-[a-z0-9]{6,24}$/;
const MACHINE_ID = /^[a-z0-9]{8,24}$/;
const HOST_LABEL = /^[0-9A-Z]+机$/i;
const ATTEMPT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const ISO_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const AUTODL_OFFSET_MS = 8 * 60 * 60 * 1000;
const STOP_POLL_ATTEMPTS = 16;
const ARM_POLL_ATTEMPTS = 8;
const POLL_INTERVAL_MS = 750;
const TRANSIENT_READ_CODES = new Set(['instance_read_failed', 'instance_not_found']);
const FORBIDDEN_TIMER_DIALOG = /删除|释放|批量|立即关机|重启|重建|重置|销毁|退费|退款|续费|扩容|克隆|迁移|镜像|快照/;
const FORBIDDEN_STOP_DIALOG = /删除|释放|批量|定时关机|重启|重建|重置|销毁|退费|退款|续费|扩容|克隆|迁移|镜像|快照/;

class Blocked extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

function stop(code) {
  throw new Blocked(code);
}

function sha256(value) {
  return createHash('sha256').update(value).digest('hex');
}

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function safeText(value, max, pattern = null) {
  if (typeof value !== 'string' || value.length < 1 || value.length > max) return false;
  if ([...value].some((ch) => ch.charCodeAt(0) < 32 || (ch.charCodeAt(0) >= 127 && ch.charCodeAt(0) <= 159))) return false;
  return pattern ? pattern.test(value) : true;
}

function safeInteger(value, low, high) {
  return Number.isSafeInteger(value) && value >= low && value <= high;
}

function parseArgs(argv) {
  if (!Array.isArray(argv) || argv.length !== 9 || !COMMANDS.has(argv[0])) stop('arguments_invalid');
  if (argv.slice(1).some((value) => typeof value !== 'string' || !value || /[\u0000\r\n]/.test(value))) {
    stop('arguments_invalid');
  }
  const result = { command: argv[0] };
  const seen = new Set();
  for (let index = 1; index < argv.length; index += 2) {
    const flag = argv[index];
    const value = argv[index + 1];
    if (!REQUIRED_OPTIONS.has(flag) || seen.has(flag) || typeof value !== 'string' || !path.isAbsolute(value)) {
      stop('arguments_invalid');
    }
    seen.add(flag);
    result[flag.slice(2).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())] = path.normalize(value);
  }
  if (seen.size !== REQUIRED_OPTIONS.size) stop('arguments_invalid');
  return result;
}

// JSON.parse accepts duplicate object keys and silently keeps the last one. Parse the grammar
// far enough to reject duplicates before accepting security-relevant bindings and order state.
function assertNoDuplicateKeys(text, code) {
  let index = 0;
  const bad = () => stop(code);
  const ws = () => {
    while (index < text.length && /[ \t\r\n]/.test(text[index])) index += 1;
  };
  const scanString = () => {
    if (text[index] !== '"') bad();
    index += 1;
    while (index < text.length) {
      const ch = text[index++];
      if (ch === '"') return;
      if (ch.charCodeAt(0) < 32) bad();
      if (ch !== '\\') continue;
      if (index >= text.length) bad();
      const escaped = text[index++];
      if (escaped === 'u') {
        if (!/^[0-9a-fA-F]{4}$/.test(text.slice(index, index + 4))) bad();
        index += 4;
      } else if (!'"\\/bfnrt'.includes(escaped)) {
        bad();
      }
    }
    bad();
  };
  const scanValue = () => {
    ws();
    const ch = text[index];
    if (ch === '"') {
      scanString();
      return;
    }
    if (ch === '{') {
      index += 1;
      ws();
      if (text[index] === '}') {
        index += 1;
        return;
      }
      const keys = new Set();
      for (;;) {
        ws();
        const start = index;
        scanString();
        let key;
        try {
          key = JSON.parse(text.slice(start, index));
        } catch {
          bad();
        }
        if (keys.has(key)) bad();
        keys.add(key);
        ws();
        if (text[index++] !== ':') bad();
        scanValue();
        ws();
        if (text[index] === '}') {
          index += 1;
          return;
        }
        if (text[index++] !== ',') bad();
      }
    }
    if (ch === '[') {
      index += 1;
      ws();
      if (text[index] === ']') {
        index += 1;
        return;
      }
      for (;;) {
        scanValue();
        ws();
        if (text[index] === ']') {
          index += 1;
          return;
        }
        if (text[index++] !== ',') bad();
      }
    }
    for (const literal of ['true', 'false', 'null']) {
      if (text.startsWith(literal, index)) {
        index += literal.length;
        return;
      }
    }
    const number = text.slice(index).match(/^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/);
    if (!number) bad();
    index += number[0].length;
  };
  try {
    scanValue();
    ws();
    if (index !== text.length) bad();
  } catch (error) {
    if (error instanceof Blocked) throw error;
    bad();
  }
}

async function readJsonFile(file, maxBytes, code) {
  let stat;
  try {
    stat = await lstat(file);
  } catch {
    stop(code);
  }
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size > maxBytes) stop(code);
  let raw;
  try {
    raw = await readFile(file);
  } catch {
    stop(code);
  }
  if (raw.byteLength > maxBytes) stop(code);
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(raw);
  } catch {
    stop(code);
  }
  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
  assertNoDuplicateKeys(text, code);
  try {
    return JSON.parse(text);
  } catch {
    stop(code);
  }
}

function validateBinding(value) {
  const keys = [
    'jobId', 'teamId', 'specHash', 'quoteDigest', 'instanceUuid', 'machineId',
    'startedAtMs', 'deadlineMs', 'hourlyMills', 'maxTotalCents',
  ];
  if (!isPlainObject(value) || Object.keys(value).length !== keys.length
      || keys.some((key) => !Object.hasOwn(value, key))) stop('binding_invalid');
  if (!safeText(value.jobId, 64, SAFE_ID) || !safeText(value.teamId, 64, SAFE_ID)) stop('binding_invalid');
  if (typeof value.specHash !== 'string' || !HEX64.test(value.specHash)
      || typeof value.quoteDigest !== 'string' || !HEX64.test(value.quoteDigest)) stop('binding_invalid');
  if (typeof value.instanceUuid !== 'string' || !INSTANCE_UUID.test(value.instanceUuid)
      || typeof value.machineId !== 'string' || !MACHINE_ID.test(value.machineId)
      || value.instanceUuid.split('-')[0] !== value.machineId) stop('binding_identity_invalid');
  if (!safeInteger(value.startedAtMs, 1, 9_000_000_000_000)
      || !safeInteger(value.deadlineMs, 1, 9_000_000_000_000)
      || value.deadlineMs <= value.startedAtMs) stop('binding_time_invalid');
  if (!safeInteger(value.hourlyMills, 1, Number.MAX_SAFE_INTEGER)
      || !safeInteger(value.maxTotalCents, 1, Number.MAX_SAFE_INTEGER)
      || BigInt(value.hourlyMills) > BigInt(value.maxTotalCents) * 10n) stop('binding_money_invalid');
  return value;
}

function canonicalIsoMs(value, code) {
  if (typeof value !== 'string' || !ISO_UTC.test(value)) stop(code);
  const ms = Date.parse(value);
  if (!Number.isFinite(ms) || new Date(ms).toISOString() !== value) stop(code);
  return ms;
}

function validateOrder(value, binding) {
  if (!isPlainObject(value)) stop('order_invalid');
  const allowed = new Set([
    'status', 'operation', 'sourceInstanceUuid', 'copyDataDisk', 'optimizeSparseFiles',
    'attempt', 'name', 'machineId', 'region', 'imageUuid', 'extraDataDiskGb', 'quote',
    'createdAt', 'instanceUuid', 'acceptedAt',
  ]);
  const required = [
    'status', 'operation', 'copyDataDisk', 'optimizeSparseFiles', 'attempt', 'name',
    'machineId', 'region', 'imageUuid', 'extraDataDiskGb', 'quote', 'createdAt',
    'instanceUuid', 'acceptedAt',
  ];
  if (Object.keys(value).some((key) => !allowed.has(key)) || required.some((key) => !Object.hasOwn(value, key))) {
    stop('order_invalid');
  }
  if (value.status !== 'accepted') stop('order_status_not_accepted');
  if (value.operation !== 'create') stop('order_operation_invalid');
  if (value.sourceInstanceUuid !== undefined && value.sourceInstanceUuid !== null && value.sourceInstanceUuid !== '') {
    stop('order_source_invalid');
  }
  if (value.copyDataDisk !== false || value.optimizeSparseFiles !== false || value.extraDataDiskGb !== 0) {
    stop('order_shape_invalid');
  }
  if (typeof value.attempt !== 'string' || !ATTEMPT_ID.test(value.attempt)) stop('order_invalid');
  if (typeof value.name !== 'string' || value.name !== `autodl-new-${value.attempt.slice(0, 8)}`) {
    stop('order_attempt_name_mismatch');
  }
  if (typeof value.machineId !== 'string' || value.machineId !== binding.machineId) stop('order_machine_mismatch');
  if (typeof value.instanceUuid !== 'string' || value.instanceUuid !== binding.instanceUuid
      || !INSTANCE_UUID.test(value.instanceUuid) || value.instanceUuid.split('-')[0] !== value.machineId) {
    stop('order_instance_mismatch');
  }
  if (!safeText(value.region, 40, SAFE_REGION) || !safeText(value.imageUuid, 128, SAFE_TOKEN)) stop('order_invalid');
  if (!isPlainObject(value.quote) || Object.keys(value.quote).length !== 2
      || !Object.hasOwn(value.quote, 'gpuHourlyCny') || !Object.hasOwn(value.quote, 'diskDailyCny')) {
    stop('order_quote_invalid');
  }
  const hourly = value.quote.gpuHourlyCny;
  if (typeof hourly !== 'number' || !Number.isFinite(hourly) || hourly <= 0) stop('order_quote_invalid');
  const scaled = hourly * 1000;
  const mills = Math.round(scaled);
  if (!Number.isSafeInteger(mills) || Math.abs(scaled - mills) > 1e-6 || mills !== binding.hourlyMills) {
    stop('order_quote_mismatch');
  }
  if (BigInt(mills) > BigInt(binding.maxTotalCents) * 10n) stop('order_quote_mismatch');
  const disk = value.quote.diskDailyCny;
  if (disk !== 0) stop('order_disk_cost_unverified');
  const createdMs = canonicalIsoMs(value.createdAt, 'order_invalid');
  const acceptedMs = canonicalIsoMs(value.acceptedAt, 'order_invalid');
  if (acceptedMs < createdMs) stop('order_time_invalid');
  return { instanceUuid: value.instanceUuid, machineId: value.machineId, name: value.name };
}

async function loadAdapter(adapterDir, runtimeDir) {
  const modulePath = path.join(adapterDir, 'src', 'adapters', 'autodl.mjs');
  let stat;
  try {
    stat = await lstat(modulePath);
  } catch {
    stop('adapter_unavailable');
  }
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size < 1 || stat.size > MAX_ADAPTER_BYTES) {
    stop('adapter_invalid');
  }
  let realRoot;
  let realModule;
  try {
    [realRoot, realModule] = await Promise.all([realpath(adapterDir), realpath(modulePath)]);
  } catch {
    stop('adapter_invalid');
  }
  const relative = path.relative(realRoot, realModule);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) stop('adapter_invalid');
  let module;
  try {
    module = await import(pathToFileURL(realModule).href);
  } catch {
    stop('adapter_load_failed');
  }
  if (typeof module.AutoDLBrowserAdapter !== 'function') stop('adapter_contract_invalid');
  let adapter;
  try {
    adapter = new module.AutoDLBrowserAdapter(path.resolve(runtimeDir));
  } catch {
    stop('adapter_init_failed');
  }
  for (const name of ['login', 'checkLogin', 'findInstanceRow', 'close']) {
    if (typeof adapter[name] !== 'function') stop('adapter_contract_invalid');
  }
  return adapter;
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function containsExactToken(text, token) {
  return new RegExp(`(?:^|[^A-Za-z0-9_-])${escapeRegExp(token)}(?=$|[^A-Za-z0-9_-])`).test(text);
}

function validateInstanceInfo(info, binding, fingerprint = null) {
  if (!isPlainObject(info)) stop('instance_invalid');
  if (info.id !== binding.instanceUuid) stop('instance_identity_mismatch');
  if (typeof info.stopped !== 'boolean' || typeof info.running !== 'boolean' || typeof info.failed !== 'boolean') {
    stop('instance_state_invalid');
  }
  if (info.stopped && info.running) stop('instance_state_ambiguous');
  if (info.failed) stop('instance_failed');
  if (!safeText(info.gpuModel, 120)) stop('instance_gpu_invalid');
  if (info.gpuCount !== 1) stop('instance_gpu_count_invalid');
  if (!safeText(info.region, 120)) stop('instance_region_invalid');
  if (typeof info.hostNumber !== 'string' || !HOST_LABEL.test(info.hostNumber)) stop('instance_host_label_invalid');
  if (typeof info.progress !== 'string') stop('instance_state_invalid');
  const next = {
    instanceUuid: info.id,
    machineId: binding.machineId,
    hostNumber: info.hostNumber,
    gpuModel: info.gpuModel,
    region: info.region,
    gpuCount: info.gpuCount,
  };
  if (fingerprint && JSON.stringify(next) !== JSON.stringify(fingerprint)) stop('instance_changed');
  let state = 'transitional';
  if (info.stopped && !info.running && !info.progress) state = 'shutdown';
  else if (info.running && !info.stopped && !info.progress) state = 'running';
  return { state, fingerprint: next };
}

function assertRawRowIdentity(text, binding, info) {
  if (typeof text !== 'string' || !text) stop('instance_evidence_invalid');
  if (!containsExactToken(text, binding.instanceUuid)) stop('instance_row_identity_mismatch');
  if (!containsExactToken(text, info.hostNumber)) stop('instance_row_host_mismatch');
  if (!containsExactToken(text, binding.orderName)) stop('instance_row_name_mismatch');
  const gpuPattern = new RegExp(`${escapeRegExp(info.gpuModel)}\\s*[×xX*]\\s*(\\d+)\\s*卡?`, 'g');
  const gpuMatches = [...normalizeRowText(text).matchAll(gpuPattern)];
  if (!gpuMatches.length || gpuMatches.some((match) => Number(match[1]) !== info.gpuCount)) {
    stop('instance_row_hardware_mismatch');
  }
}

async function readRowText(row, code) {
  try {
    let count = await row.count();
    if (count !== 1) stop('instance_row_ambiguous');
    return await row.innerText({ timeout: 5000 });
  } catch (error) {
    if (error instanceof Blocked) throw error;
    stop(code);
  }
}

async function readObservation(adapter, binding, fingerprint = null) {
  let found;
  try {
    found = await adapter.findInstanceRow(binding.instanceUuid);
  } catch {
    stop('instance_read_failed');
  }
  if (!isPlainObject(found) || !found.row || !isPlainObject(found.info)) stop('instance_read_failed');
  const checked = validateInstanceInfo(found.info, binding, fingerprint);
  const text = await readRowText(found.row, 'instance_read_failed');
  assertRawRowIdentity(text, binding, found.info);
  const observedAtMs = Date.now();
  if (!safeInteger(observedAtMs, 1, 9_000_000_000_000)) stop('clock_invalid');
  return {
    row: found.row,
    info: found.info,
    text,
    observedAtMs,
    state: checked.state,
    fingerprint: checked.fingerprint,
  };
}

function normalizeRowText(text) {
  return String(text).replace(/\r\n?/g, '\n');
}

function evidenceHash(observation, binding, derived = {}) {
  const evidence = {
    schema: 1,
    kind: 'autodl_power_read_observation',
    instanceUuid: observation.info.id,
    machineId: binding.machineId,
    hostNumber: observation.info.hostNumber,
    gpuModel: observation.info.gpuModel,
    region: observation.info.region,
    gpuCount: observation.info.gpuCount,
    powerState: observation.state,
    rowText: normalizeRowText(observation.text),
    observedAtMs: observation.observedAtMs,
  };
  if (derived.scheduledForMs !== undefined) evidence.scheduledForMs = derived.scheduledForMs;
  if (derived.stoppedAtMs !== undefined) {
    evidence.stoppedAtMs = derived.stoppedAtMs;
    evidence.stoppedAtBasis = derived.stoppedAtBasis;
  }
  return sha256(Buffer.from(JSON.stringify(evidence), 'utf8'));
}

function parseBeijingDateTime(match) {
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = match[6] === undefined ? 0 : Number(match[6]);
  if (year < 2000 || year > 2100 || month < 1 || month > 12 || day < 1 || day > 31
      || hour > 23 || minute > 59 || second > 59) return null;
  const wallMs = Date.UTC(year, month - 1, day, hour, minute, second);
  const check = new Date(wallMs);
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day
      || check.getUTCHours() !== hour || check.getUTCMinutes() !== minute || check.getUTCSeconds() !== second) return null;
  return wallMs - AUTODL_OFFSET_MS;
}

const DATE_TIME_PATTERN = /(\d{4})[-/](\d{2})[-/](\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/g;

function dateTimes(text) {
  const rows = [];
  const raw = String(text);
  for (const match of raw.matchAll(DATE_TIME_PATTERN)) {
    const ms = parseBeijingDateTime(match);
    if (ms === null) continue;
    rows.push({ match, ms, start: match.index, end: match.index + match[0].length });
  }
  return { raw, rows };
}

function extractScheduledForMs(text) {
  const { raw, rows } = dateTimes(text);
  const found = new Set();
  for (const row of rows) {
    const before = raw.slice(Math.max(0, row.start - 48), row.start);
    const after = raw.slice(row.end, Math.min(raw.length, row.end + 40));
    const nearby = before.slice(-28) + after.slice(0, 28);
    if (/释放|到期|租期|续费|过期|下架/.test(nearby)) continue;
    const labelBefore = /(?:定时关机|自动关机|计划关机|定时停机|关机时间|停机时间)(?:时间|日期)?\s*[:：]?\s*$/.test(before)
      || /(?:^|[\s（(，,、:：])关机\s*$/.test(before);
    const labelAfter = /^\s*(?:定时关机|自动关机|计划关机|定时停机)/.test(after);
    const shutdownAfter = /^\s*(?:[（(][^）)\n]{0,12}[）)])?\s*(?:关机|停机)(?=$|[\s:：])/.test(after);
    if (labelBefore || labelAfter || shutdownAfter) found.add(row.ms);
  }
  if (found.size > 1) stop('timer_ambiguous');
  return found.size === 1 ? [...found][0] : null;
}

function extractPlatformStoppedAtMs(text) {
  const { raw, rows } = dateTimes(text);
  const found = new Set();
  for (const row of rows) {
    const before = raw.slice(Math.max(0, row.start - 32), row.start);
    // "释放时间/停机时间" is a scheduled release deadline on AutoDL, not proof of when power-off
    // happened. Only accept labels that explicitly describe an observed stop time.
    if (row.match[6] !== undefined
        && /(?:实际关机时间|实际停机时间|实际停止时间|关机时间|停止时间|已关机时间|关机于|停机于)\s*[:：]?\s*$/.test(before)) {
      found.add(row.ms);
    }
  }
  if (found.size > 1) stop('stop_time_ambiguous');
  return found.size === 1 ? [...found][0] : null;
}

function formatAutoDLMinute(epochMs) {
  const shifted = new Date(epochMs + AUTODL_OFFSET_MS).toISOString();
  return `${shifted.slice(0, 16).replace('T', ' ')}:00`;
}

function shutdownReceipt(observation, binding) {
  const reported = extractPlatformStoppedAtMs(observation.text);
  let stoppedAtMs;
  let stoppedAtBasis;
  if (reported !== null) {
    if (reported > observation.observedAtMs) stop('stop_time_invalid');
    stoppedAtMs = reported;
    stoppedAtBasis = 'platform_reported';
  } else {
    stoppedAtMs = observation.observedAtMs;
    stoppedAtBasis = 'first_observed_upper_bound';
  }
  const sourceSha256 = evidenceHash(observation, binding, { stoppedAtMs, stoppedAtBasis });
  return {
    instanceUuid: observation.info.id,
    machineId: binding.machineId,
    status: 'shutdown',
    stoppedAtMs,
    observedAtMs: observation.observedAtMs,
    sourceSha256,
    stoppedAtBasis,
  };
}

function armedReceipt(observation, binding, scheduledForMs) {
  const sourceSha256 = evidenceHash(observation, binding, { scheduledForMs });
  return {
    status: 'armed',
    instanceUuid: observation.info.id,
    machineId: binding.machineId,
    deadlineMs: binding.deadlineMs,
    scheduledForMs,
    hostNumber: observation.info.hostNumber,
    gpuModel: observation.info.gpuModel,
    gpuCount: observation.info.gpuCount,
    observedAtMs: observation.observedAtMs,
    sourceSha256,
  };
}

async function locatorCount(locator, code) {
  try {
    return await locator.count();
  } catch {
    stop(code);
  }
}

async function pause(page, ms) {
  if (!page || typeof page.waitForTimeout !== 'function') stop('adapter_contract_invalid');
  try {
    await page.waitForTimeout(ms);
  } catch {
    stop('adapter_wait_failed');
  }
}

async function clickOnce(locator, timeout) {
  try {
    await locator.click({ timeout });
    return true;
  } catch {
    return false;
  }
}

async function pinTargetRow(observation, binding) {
  let pinned;
  try {
    pinned = observation.row.filter({ hasText: binding.instanceUuid });
  } catch {
    stop('adapter_contract_invalid');
  }
  if (await locatorCount(pinned, 'instance_row_ambiguous') !== 1) stop('instance_row_ambiguous');
  return pinned;
}

async function dismissDialog(page) {
  try {
    if (page?.keyboard && typeof page.keyboard.press === 'function') await page.keyboard.press('Escape');
  } catch {
    // The caller closes the adapter in finally; never turn dialog dismissal into a second action.
  }
}

function dangerousPrompt(text, pattern) {
  // Strip only a short explicit negation with a bounded, harmless object. Never consume the rest
  // of the sentence: "不会删除数据并释放实例" must still expose the later 释放 action.
  const normalized = String(text).replace(/不(?:会|将)?(?:删除|释放|销毁|退费|退款)(?:实例(?:及数据)?|数据|资源|磁盘)?/g, '');
  return pattern.test(normalized);
}

async function pollForShutdown(adapter, binding, fingerprint, attempts) {
  for (let turn = 0; turn < attempts; turn += 1) {
    await pause(adapter.page, POLL_INTERVAL_MS);
    try {
      const observation = await readObservation(adapter, binding, fingerprint);
      if (observation.state === 'shutdown') return observation;
    } catch (error) {
      if (error instanceof Blocked && TRANSIENT_READ_CODES.has(error.code)) continue;
      throw error;
    }
  }
  stop('shutdown_unconfirmed');
}

async function runStatus(adapter, binding, first) {
  if (first.state === 'shutdown') return shutdownReceipt(first, binding);
  if (first.state !== 'running') stop('instance_status_unverified');
  const scheduledForMs = extractScheduledForMs(first.text);
  const derived = scheduledForMs === null ? {} : { scheduledForMs };
  const sourceSha256 = evidenceHash(first, binding, derived);
  return {
    status: 'running',
    instanceUuid: first.info.id,
    machineId: binding.machineId,
    hostNumber: first.info.hostNumber,
    gpuModel: first.info.gpuModel,
    gpuCount: first.info.gpuCount,
    ...(scheduledForMs === null ? {} : { scheduledForMs }),
    observedAtMs: first.observedAtMs,
    sourceSha256,
  };
}

async function runArm(adapter, binding, first) {
  if (first.state === 'shutdown') return shutdownReceipt(first, binding);
  if (first.state !== 'running') stop('instance_not_running');
  const existing = extractScheduledForMs(first.text);
  if (existing !== null) {
    if (existing > binding.deadlineMs) stop('existing_timer_after_deadline');
    if (existing <= first.observedAtMs) stop('existing_timer_stale');
    return armedReceipt(first, binding, existing);
  }
  const targetMs = Math.floor(binding.deadlineMs / 60000) * 60000;
  if (targetMs <= Date.now() + 1000) stop('deadline_not_armable');
  const targetText = formatAutoDLMinute(targetMs);
  const current = await readObservation(adapter, binding, first.fingerprint);
  if (current.state === 'shutdown') return shutdownReceipt(current, binding);
  if (current.state !== 'running') stop('instance_not_running');
  const appeared = extractScheduledForMs(current.text);
  if (appeared !== null) {
    if (appeared > binding.deadlineMs) stop('existing_timer_after_deadline');
    if (appeared <= current.observedAtMs) stop('existing_timer_stale');
    return armedReceipt(current, binding, appeared);
  }
  const page = adapter.page;
  const pinnedRow = await pinTargetRow(current, binding);
  const anyDialog = page.locator('.el-message-box:visible,.el-dialog:visible,.el-popconfirm:visible');
  if (await locatorCount(anyDialog, 'adapter_contract_invalid') !== 0) stop('unexpected_existing_dialog');
  const setButton = pinnedRow.getByText('设置定时关机', { exact: true });
  if (await locatorCount(setButton, 'adapter_contract_invalid') !== 1) stop('arm_button_invalid');
  const rowBeforeClick = await readRowText(pinnedRow, 'arm_read_failed');
  assertRawRowIdentity(rowBeforeClick, binding, current.info);
  if (!textShowsRunning(rowBeforeClick)) stop('instance_changed_before_action');
  if (extractScheduledForMs(rowBeforeClick) !== null) stop('instance_changed_before_action');
  if (!await clickOnce(setButton, 4500)) stop('arm_action_unconfirmed');
  await pause(page, 350);
  const timerDialog = page.locator('.el-dialog:visible,[role=dialog]:visible:not(:has(.el-dialog))').filter({ hasText: '定时关机' });
  if (await locatorCount(timerDialog, 'arm_dialog_invalid') !== 1) stop('arm_dialog_invalid');
  let prompt;
  try {
    prompt = await timerDialog.innerText({ timeout: 2000 });
  } catch {
    stop('arm_dialog_invalid');
  }
  if (typeof prompt !== 'string' || !prompt.includes('定时关机') || dangerousPrompt(prompt, FORBIDDEN_TIMER_DIALOG)) {
    await dismissDialog(page);
    stop('unexpected_arm_dialog');
  }
  const inputs = timerDialog.locator('input:visible');
  if (await locatorCount(inputs, 'arm_input_invalid') !== 1) {
    await dismissDialog(page);
    stop('arm_input_invalid');
  }
  const input = inputs.first();
  let currentValue;
  try {
    currentValue = String(await input.inputValue({ timeout: 2000 })).trim();
  } catch {
    await dismissDialog(page);
    stop('arm_input_invalid');
  }
  if (currentValue) {
    await dismissDialog(page);
    stop('existing_timer_unverified');
  }
  try {
    await input.fill(targetText, { timeout: 3500 });
    await input.press('Enter', { timeout: 2000 });
    await input.blur({ timeout: 2000 });
  } catch {
    await dismissDialog(page);
    stop('arm_input_failed');
  }
  let shown;
  try {
    shown = String(await input.inputValue({ timeout: 2000 })).replace(/\s+/g, ' ').trim();
  } catch {
    await dismissDialog(page);
    stop('arm_input_failed');
  }
  if (shown.slice(0, 16) !== targetText.slice(0, 16)) {
    await dismissDialog(page);
    stop('arm_time_not_applied');
  }
  const rowBeforeConfirm = await readRowText(pinnedRow, 'arm_read_failed');
  assertRawRowIdentity(rowBeforeConfirm, binding, current.info);
  if (!textShowsRunning(rowBeforeConfirm)) {
    await dismissDialog(page);
    stop('instance_changed_before_confirm');
  }
  if (extractScheduledForMs(rowBeforeConfirm) !== null) {
    await dismissDialog(page);
    stop('arm_changed_before_confirm');
  }
  if (await locatorCount(timerDialog, 'arm_dialog_invalid') !== 1) stop('arm_dialog_invalid');
  let promptNow;
  try {
    promptNow = await timerDialog.innerText({ timeout: 2000 });
  } catch {
    stop('arm_dialog_invalid');
  }
  if (typeof promptNow !== 'string' || !promptNow.includes('定时关机') || dangerousPrompt(promptNow, FORBIDDEN_TIMER_DIALOG)) {
    await dismissDialog(page);
    stop('unexpected_arm_dialog');
  }
  let buttonNames;
  try {
    buttonNames = await timerDialog.getByRole('button').allTextContents();
  } catch {
    await dismissDialog(page);
    stop('arm_dialog_invalid');
  }
  if (!Array.isArray(buttonNames)
      || buttonNames.some((name) => FORBIDDEN_TIMER_DIALOG.test(String(name).replace(/\s+/g, '')))) {
    await dismissDialog(page);
    stop('unexpected_arm_dialog');
  }
  const confirm = timerDialog.getByRole('button', { name: /^(?:确\s*定|确\s*认|确认定时关机)$/ });
  if (await locatorCount(confirm, 'arm_confirm_invalid') !== 1) {
    await dismissDialog(page);
    stop('arm_confirm_invalid');
  }
  await clickOnce(confirm, 3500);
  for (let turn = 0; turn < ARM_POLL_ATTEMPTS; turn += 1) {
    await pause(page, POLL_INTERVAL_MS);
    let observation;
    try {
      observation = await readObservation(adapter, binding, current.fingerprint);
    } catch (error) {
      if (error instanceof Blocked && TRANSIENT_READ_CODES.has(error.code)) continue;
      throw error;
    }
    if (observation.state === 'shutdown') return shutdownReceipt(observation, binding);
    if (observation.state !== 'running') continue;
    const scheduledForMs = extractScheduledForMs(observation.text);
    if (scheduledForMs === null) continue;
    if (scheduledForMs > binding.deadlineMs) stop('armed_after_deadline');
    if (scheduledForMs <= observation.observedAtMs) continue;
    return armedReceipt(observation, binding, scheduledForMs);
  }
  stop('arm_unconfirmed');
}

function textShowsStopped(text) {
  return /(?:^|\n)\s*(?:状态\s*[:：]\s*)?已关机(?=$|[\s（(，、])/.test(normalizeRowText(text));
}

function textShowsRunning(text) {
  return /(?:^|\n)\s*(?:状态\s*[:：]\s*)?(?:运行中|已开机)(?=$|[\s（(，、])/.test(normalizeRowText(text));
}

function textShowsStopping(text) {
  return /(?:^|\n)\s*(?:状态\s*[:：]\s*)?关机中(?=$|[\s（(，、])/.test(normalizeRowText(text));
}

async function runStop(adapter, binding, first) {
  if (first.state === 'shutdown') return shutdownReceipt(first, binding);
  if (first.state !== 'running') {
    if (!normalizeRowText(first.text).includes('关机中')) stop('instance_not_running');
    const settled = await pollForShutdown(adapter, binding, first.fingerprint, STOP_POLL_ATTEMPTS);
    return shutdownReceipt(settled, binding);
  }
  const current = await readObservation(adapter, binding, first.fingerprint);
  if (current.state === 'shutdown') return shutdownReceipt(current, binding);
  if (current.state !== 'running') {
    if (!textShowsStopping(current.text)) stop('instance_not_running');
    const settled = await pollForShutdown(adapter, binding, current.fingerprint, STOP_POLL_ATTEMPTS);
    return shutdownReceipt(settled, binding);
  }
  const page = adapter.page;
  const pinnedRow = await pinTargetRow(current, binding);
  const anyDialog = page.locator('.el-message-box:visible,.el-dialog:visible,.el-popconfirm:visible');
  if (await locatorCount(anyDialog, 'adapter_contract_invalid') !== 0) stop('unexpected_existing_dialog');
  const button = pinnedRow.getByRole('button', { name: /^(?:立即)?关机$/, exact: true });
  if (await locatorCount(button, 'adapter_contract_invalid') !== 1) stop('shutdown_button_invalid');
  const rowBeforeClick = await readRowText(pinnedRow, 'stop_read_failed');
  assertRawRowIdentity(rowBeforeClick, binding, current.info);
  if (!textShowsRunning(rowBeforeClick)) stop('instance_changed_before_action');
  await clickOnce(button, 4200);
  await pause(page, 850);
  const dialogs = page.locator('.el-message-box:visible,.el-dialog:visible,.el-popconfirm:visible');
  const dialogCount = await locatorCount(dialogs, 'stop_dialog_check_failed');
  if (dialogCount > 1) stop('multiple_shutdown_dialogs');
  if (dialogCount === 1) {
    let prompt;
    try {
      prompt = await dialogs.innerText({ timeout: 2000 });
    } catch {
      stop('shutdown_dialog_invalid');
    }
    if (typeof prompt !== 'string' || !prompt.includes('关机') || dangerousPrompt(prompt, FORBIDDEN_STOP_DIALOG)) {
      stop('unexpected_shutdown_dialog');
    }
    let buttonNames;
    try {
      buttonNames = await dialogs.getByRole('button').allTextContents();
    } catch {
      stop('shutdown_dialog_invalid');
    }
    if (!Array.isArray(buttonNames)
        || buttonNames.some((name) => FORBIDDEN_STOP_DIALOG.test(String(name).replace(/\s+/g, '')))) {
      stop('unexpected_shutdown_dialog');
    }
    const confirm = dialogs.getByRole('button', { name: /^(?:确\s*定|确\s*认|确认关机|立即关机)$/ });
    if (await locatorCount(confirm, 'shutdown_confirm_invalid') !== 1) stop('shutdown_confirm_invalid');
    const rowBeforeConfirm = await readRowText(pinnedRow, 'stop_read_failed');
    assertRawRowIdentity(rowBeforeConfirm, binding, current.info);
    if (textShowsRunning(rowBeforeConfirm)) {
      if (await locatorCount(dialogs, 'shutdown_dialog_invalid') !== 1) stop('shutdown_dialog_invalid');
      let promptNow;
      try {
        promptNow = await dialogs.innerText({ timeout: 2000 });
      } catch {
        stop('shutdown_dialog_invalid');
      }
      if (typeof promptNow !== 'string' || !promptNow.includes('关机') || dangerousPrompt(promptNow, FORBIDDEN_STOP_DIALOG)) {
        stop('unexpected_shutdown_dialog');
      }
      await clickOnce(confirm, 3500);
    } else if (!textShowsStopped(rowBeforeConfirm) && !textShowsStopping(rowBeforeConfirm)) {
      stop('instance_changed_before_confirm');
    }
  }
  const settled = await pollForShutdown(adapter, binding, current.fingerprint, STOP_POLL_ATTEMPTS);
  return shutdownReceipt(settled, binding);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const binding = validateBinding(await readJsonFile(args.binding, MAX_BINDING_BYTES, 'binding_unreadable'));
  const order = validateOrder(await readJsonFile(args.order, MAX_ORDER_BYTES, 'order_unreadable'), binding);
  if (order.machineId !== binding.machineId || order.instanceUuid !== binding.instanceUuid) stop('order_identity_mismatch');
  const target = { ...binding, orderName: order.name };
  if (args.command === 'arm' && Math.floor(binding.deadlineMs / 60000) * 60000 <= Date.now() + 1000) {
    stop('deadline_not_armable');
  }
  let adapter = null;
  try {
    adapter = await loadAdapter(args.adapterDir, args.runtimeDir);
    try {
      await adapter.login();
    } catch {
      stop('adapter_session_failed');
    }
    let checked;
    try {
      checked = await adapter.checkLogin();
    } catch {
      stop('adapter_session_failed');
    }
    if (checked?.session?.state !== 'ready') stop('adapter_session_not_ready');
    if (!adapter.page || typeof adapter.page.locator !== 'function') stop('adapter_page_invalid');
    const first = await readObservation(adapter, target);
    let result;
    if (args.command === 'status') result = await runStatus(adapter, target, first);
    else if (args.command === 'arm') result = await runArm(adapter, target, first);
    else result = await runStop(adapter, target, first);
    process.stdout.write(`${JSON.stringify(result)}\n`);
    process.exitCode = 0;
  } finally {
    if (adapter && typeof adapter.close === 'function') {
      try {
        await adapter.close();
      } catch {
        // Closing is cleanup only and must not mask the one-line receipt already decided.
      }
    }
  }
}

main().catch((error) => {
  const known = error instanceof Blocked;
  const code = known ? error.code : 'internal_error';
  process.stdout.write(`${JSON.stringify({ ok: false, status: 'blocked', error: { code } })}\n`);
  process.exitCode = code === 'arguments_invalid' ? 2 : 3;
});
