#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { lstat, readFile } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const SCHEMA_VERSION = 1;
const MAX_PLAN_BYTES = 64 * 1024;
const MAX_JOB_FILE_BYTES = 256 * 1024;
const MAX_AUTH_BYTES = 8 * 1024;
const PUBLIC_REGION_URL = 'https://fe-config-backend.autodl.com/api/v1/autodl/region/tag';
const MAIN_ENDPOINTS = Object.freeze({
  images: 'https://www.autodl.com/api/v1/image/all',
  machines: 'https://www.autodl.com/api/v1/user/machine/list',
  quote: 'https://www.autodl.com/api/v1/order/price/preview',
  create: 'https://www.autodl.com/api/v1/order/instance/create/payg',
});
const SUB_USER_ENDPOINTS = Object.freeze({
  images: 'https://www.autodl.com/api/v1/sub_user/image/all',
  machines: 'https://www.autodl.com/api/v1/sub_user/user/machine/list',
  quote: 'https://www.autodl.com/api/v1/sub_user/order/price/preview',
  create: 'https://www.autodl.com/api/v1/sub_user/order/instance/create/payg',
});
const PLAN_KEYS = new Set([
  'schema_version', 'team_id', 'batch_id', 'job_id', 'authorization_id',
  'authorization_digest', 'quote_digest', 'machine_id', 'region', 'region_sign',
  'gpu_model', 'image_preference', 'base_image_uuid', 'observed_image',
  'observed_price_cny', 'observed_price_mills', 'max_hourly_cents',
  'duration_hours', 'max_total_cents', 'authorization_expires_epoch_ms',
  'quote_expires_epoch_ms', 'deadline_epoch_ms', 'created_at',
]);
function allowedEndpoints(subUser) {
  const endpoints = subUser ? SUB_USER_ENDPOINTS : MAIN_ENDPOINTS;
  return new Map([
    [PUBLIC_REGION_URL, 'GET'],
    [endpoints.images, 'POST'],
    [endpoints.machines, 'POST'],
    [endpoints.quote, 'POST'],
    [endpoints.create, 'POST'],
  ]);
}
const HEX64 = /^[0-9a-f]{64}$/;
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;
const SAFE_TOKEN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const SAFE_MACHINE = /^[A-Za-z0-9_-]{1,64}$/;
const SAFE_INSTANCE = /^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$/;
const SAFE_ERROR = /^[a-z][a-z0-9_]{0,63}$/;
const PRICE = /^(?:0|[1-9][0-9]*)(?:\.[0-9]{1,3})?$/;

class Blocked extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

let activePlan = null;

function sha256(raw) {
  return createHash('sha256').update(raw).digest('hex');
}

function safeText(value, max, pattern = null) {
  if (typeof value !== 'string' || value.length < 1 || value.length > max) return false;
  if ([...value].some(ch => ch.charCodeAt(0) < 32 || (ch.charCodeAt(0) >= 127 && ch.charCodeAt(0) <= 159))) return false;
  return pattern ? pattern.test(value) : true;
}

function safeInt(value, low, high) {
  return Number.isInteger(value) && value >= low && value <= high;
}

async function exists(file) {
  try {
    await lstat(file);
    return true;
  } catch (error) {
    if (error?.code === 'ENOENT') return false;
    throw error;
  }
}

async function readBounded(file, maxBytes) {
  const stat = await lstat(file);
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size > maxBytes) throw new Blocked('file_invalid');
  const raw = await readFile(file);
  if (raw.byteLength > maxBytes) throw new Blocked('file_too_large');
  return raw;
}

function parseArgs(argv) {
  const allowed = new Set(['--scripts-dir', '--job-dir', '--plan', '--plan-digest']);
  const result = {};
  if (argv.length % 2 !== 0) throw new Blocked('adapter_arguments_invalid');
  for (let index = 0; index < argv.length; index += 2) {
    const flag = argv[index];
    const value = argv[index + 1];
    if (!allowed.has(flag) || Object.hasOwn(result, flag) || typeof value !== 'string' || !value) {
      throw new Blocked('adapter_arguments_invalid');
    }
    result[flag] = value;
  }
  if (Object.keys(result).length !== allowed.size) throw new Blocked('adapter_arguments_invalid');
  if (!path.isAbsolute(result['--scripts-dir']) || !path.isAbsolute(result['--job-dir']) || !path.isAbsolute(result['--plan'])) {
    throw new Blocked('adapter_arguments_invalid');
  }
  if (!HEX64.test(result['--plan-digest'])) throw new Blocked('plan_digest_invalid');
  return result;
}

function validatePlan(plan) {
  if (!plan || typeof plan !== 'object' || Array.isArray(plan)) {
    throw new Blocked('plan_invalid');
  }
  const keys = Object.keys(plan);
  const hasSubUser = Object.hasOwn(plan, 'sub_user');
  if (hasSubUser) {
    if (plan.sub_user !== true || keys.length !== PLAN_KEYS.size + 1
        || keys.some(key => key !== 'sub_user' && !PLAN_KEYS.has(key))) {
      throw new Blocked('plan_invalid');
    }
  } else if (keys.length !== PLAN_KEYS.size || keys.some(key => !PLAN_KEYS.has(key))) {
    throw new Blocked('plan_invalid');
  }
  if (plan.schema_version !== SCHEMA_VERSION) throw new Blocked('plan_invalid');
  for (const field of ['team_id', 'batch_id', 'job_id', 'authorization_id']) {
    if (!safeText(plan[field], 64, SAFE_ID)) throw new Blocked('plan_invalid');
  }
  for (const field of ['authorization_digest', 'quote_digest']) {
    if (typeof plan[field] !== 'string' || !HEX64.test(plan[field])) throw new Blocked('plan_invalid');
  }
  if (!safeText(plan.machine_id, 64, SAFE_MACHINE) || !safeText(plan.region_sign, 64, SAFE_MACHINE)) {
    throw new Blocked('plan_invalid');
  }
  for (const field of ['region', 'gpu_model', 'image_preference']) {
    if (!safeText(plan[field], 120)) throw new Blocked('plan_invalid');
  }
  if (!safeText(plan.base_image_uuid, 128, SAFE_TOKEN)) throw new Blocked('base_image_uuid_required');
  if (!safeText(plan.observed_image, 160)) throw new Blocked('plan_invalid');
  if (!safeText(plan.observed_price_cny, 32, PRICE)) throw new Blocked('plan_invalid');
  if (!safeInt(plan.max_hourly_cents, 1, 10_000_000)) throw new Blocked('plan_invalid');
  if (!safeInt(plan.duration_hours, 1, 720)) throw new Blocked('plan_invalid');
  if (!safeInt(plan.observed_price_mills, 1, 10_000_000 * 10)) throw new Blocked('plan_invalid');
  if (Math.round(Number(plan.observed_price_cny) * 1000) !== plan.observed_price_mills) throw new Blocked('plan_invalid');
  if (plan.observed_price_mills > plan.max_hourly_cents * 10) throw new Blocked('plan_invalid');
  if (plan.max_total_cents !== plan.max_hourly_cents * plan.duration_hours) throw new Blocked('plan_invalid');
  for (const field of ['authorization_expires_epoch_ms', 'quote_expires_epoch_ms', 'deadline_epoch_ms']) {
    if (!safeInt(plan[field], 1, 9_000_000_000_000)) throw new Blocked('plan_invalid');
  }
  if (plan.deadline_epoch_ms > plan.authorization_expires_epoch_ms || plan.deadline_epoch_ms > plan.quote_expires_epoch_ms) {
    throw new Blocked('plan_invalid');
  }
  if (!safeText(plan.created_at, 32)) throw new Blocked('plan_invalid');
}

async function loadPlan(planPath, expectedDigest) {
  let raw;
  try {
    raw = await readBounded(planPath, MAX_PLAN_BYTES);
  } catch {
    throw new Blocked('approval_plan_unavailable');
  }
  if (sha256(raw) !== expectedDigest) throw new Blocked('plan_digest_mismatch');
  let plan;
  try {
    plan = JSON.parse(raw.toString('utf8'));
  } catch {
    throw new Blocked('plan_invalid');
  }
  validatePlan(plan);
  return plan;
}

function configMatches(config, plan) {
  if (!config || typeof config !== 'object' || Array.isArray(config)) return false;
  const expected = {
    operation: 'create',
    sourceInstanceUuid: '',
    copyDataDisk: true,
    optimizeSparseFiles: true,
    regionName: plan.region,
    gpuModel: plan.gpu_model,
    gpuCount: 1,
    extraDataDiskGb: 0,
    minGpuMemoryGb: 0,
    minCpuCores: 0,
    minMemoryGb: 0,
    pollIntervalMs: 2000,
    requestTimeoutMs: 15000,
    createTimeoutMs: 30000,
    imagePreference: plan.image_preference,
    baseImageUuid: plan.base_image_uuid,
    subUser: plan.sub_user === true,
    machineIds: [],
  };
  const expectedKeys = [...Object.keys(expected), 'maxGpuHourlyCny', 'maxDiskDailyCny'].sort();
  const actualKeys = Object.keys(config).sort();
  if (JSON.stringify(actualKeys) !== JSON.stringify(expectedKeys)) return false;
  for (const [key, value] of Object.entries(expected)) {
    if (Array.isArray(value)) {
      if (!Array.isArray(config[key]) || config[key].length !== 0) return false;
    } else if (typeof value === 'number') {
      if (typeof config[key] !== 'number' || !Number.isInteger(config[key]) || config[key] !== value) return false;
    } else if (typeof value === 'boolean') {
      if (config[key] !== value) return false;
    } else if (config[key] !== value) return false;
  }
  if (typeof config.maxGpuHourlyCny !== 'number' || !Number.isFinite(config.maxGpuHourlyCny)) return false;
  if (config.maxGpuHourlyCny !== plan.max_hourly_cents / 100) return false;
  return typeof config.maxDiskDailyCny === 'number' && Number.isFinite(config.maxDiskDailyCny) && config.maxDiskDailyCny === 0;
}

async function loadAccount(accountFile, expectedSubUser, mismatchCode) {
  let raw;
  try {
    raw = await readBounded(accountFile, MAX_PLAN_BYTES);
  } catch {
    throw new Blocked('job_account_unavailable');
  }
  const account = parseJson(raw, 'job_account_invalid');
  if (!account || typeof account !== 'object' || Array.isArray(account)
      || Object.keys(account).length !== 1 || typeof account.subUser !== 'boolean') {
    throw new Blocked('job_account_invalid');
  }
  if (account.subUser !== expectedSubUser) throw new Blocked(mismatchCode);
  return account;
}

function parseJson(raw, code) {
  try {
    return JSON.parse(raw.toString('utf8').replace(/^\uFEFF/, ''));
  } catch {
    throw new Blocked(code);
  }
}

function parseQuoteData(data) {
  if (!Array.isArray(data?.discount_list)) throw new Blocked('quote_invalid');
  const rows = data.discount_list.filter(row => row?.product_type === 'instance' && row?.type === 'member_discount');
  if (rows.length !== 1) throw new Blocked('quote_invalid');
  const row = rows[0];
  if (!Number.isFinite(row.origin_price) || !Number.isFinite(row.total_reduction)
      || row.origin_price < row.total_reduction || row.total_reduction < 0) {
    throw new Blocked('quote_invalid');
  }
  const disk = data.data_disk_info?.data_disk_deal_daily_price;
  if (!Number.isFinite(disk) || disk !== 0) throw new Blocked('quote_disk_not_zero');
  const hourly = (row.origin_price - row.total_reduction) / 1000;
  if (!Number.isFinite(hourly) || hourly <= 0) throw new Blocked('quote_invalid');
  const scaled = hourly * 1000;
  const mills = Math.round(scaled);
  if (Math.abs(scaled - mills) > 1e-6) throw new Blocked('quote_precision_invalid');
  return { hourly, mills, disk: disk / 1000 };
}

function verifyPricePayload(payload, plan) {
  const keys = ['charge_type', 'coupon_id_list', 'duration', 'expand_data_disk', 'machine_id', 'num'].sort();
  if (!payload || typeof payload !== 'object' || JSON.stringify(Object.keys(payload).sort()) !== JSON.stringify(keys)) {
    throw new Blocked('quote_payload_mismatch');
  }
  if (payload.charge_type !== 'payg' || !Array.isArray(payload.coupon_id_list) || payload.coupon_id_list.length !== 0
      || payload.duration !== 1 || payload.expand_data_disk !== 0 || payload.num !== 1
      || payload.machine_id !== plan.machine_id) {
    throw new Blocked('quote_payload_mismatch');
  }
}

function verifyCreatePayload(body, plan) {
  let payload;
  try {
    payload = JSON.parse(body);
  } catch {
    throw new Blocked('create_payload_mismatch');
  }
  const topKeys = ['instance_info', 'price_info'];
  const instanceKeys = [
    'base_image_uuid', 'cg_application_info', 'cg_application_uuid', 'charge_type',
    'expand_data_disk', 'instance_name', 'machine_id', 'private_image_uuid',
    'reproduction_id', 'reproduction_uuid', 'req_gpu_amount',
  ].sort();
  const priceKeys = ['charge_type', 'coupon_id_list', 'duration', 'expand_data_disk', 'machine_id', 'num'].sort();
  if (!payload || JSON.stringify(Object.keys(payload).sort()) !== JSON.stringify(topKeys)) throw new Blocked('create_payload_mismatch');
  const info = payload.instance_info;
  const price = payload.price_info;
  if (!info || JSON.stringify(Object.keys(info).sort()) !== JSON.stringify(instanceKeys)) throw new Blocked('create_payload_mismatch');
  if (!price || JSON.stringify(Object.keys(price).sort()) !== JSON.stringify(priceKeys)) throw new Blocked('create_payload_mismatch');
  const app = info.cg_application_info;
  if (!app || app.image_name !== '' || app.current_version_id !== 0 || app.current_version !== '' || app.image_id !== 0) {
    throw new Blocked('create_payload_mismatch');
  }
  if (info.machine_id !== plan.machine_id || info.charge_type !== 'payg' || info.req_gpu_amount !== 1
      || info.base_image_uuid !== plan.base_image_uuid || info.private_image_uuid !== ''
      || info.reproduction_uuid !== '' || info.cg_application_uuid !== ''
      || info.expand_data_disk !== 0 || info.reproduction_id !== 0
      || typeof info.instance_name !== 'string' || !/^autodl-new-[0-9a-f]{8}$/.test(info.instance_name)) {
    throw new Blocked('create_payload_mismatch');
  }
  if (price.machine_id !== plan.machine_id || price.charge_type !== 'payg'
      || !Array.isArray(price.coupon_id_list) || price.coupon_id_list.length !== 0
      || price.duration !== 1 || price.expand_data_disk !== 0 || price.num !== 1) {
    throw new Blocked('create_payload_mismatch');
  }
}

function pendingStateMatches(state, plan) {
  if (!state || typeof state !== 'object' || state.status !== 'pending' || state.operation !== 'create') return false;
  if (state.machineId !== plan.machine_id || state.region !== plan.region_sign || state.imageUuid !== plan.base_image_uuid) return false;
  if (state.extraDataDiskGb !== 0 || state.copyDataDisk === true) return false;
  if (state.sourceInstanceUuid !== undefined && state.sourceInstanceUuid !== null && state.sourceInstanceUuid !== '') return false;
  const quote = state.quote;
  if (!quote || !Number.isFinite(quote.gpuHourlyCny) || quote.diskDailyCny !== 0) return false;
  const scaled = quote.gpuHourlyCny * 1000;
  return Math.abs(scaled - plan.observed_price_mills) < 1e-6;
}

function orderStateMatches(state, plan) {
  if (!state || typeof state !== 'object' || state.operation !== 'create') return false;
  if (state.machineId !== plan.machine_id || state.region !== plan.region_sign || state.imageUuid !== plan.base_image_uuid) return false;
  if (state.extraDataDiskGb !== 0 || state.copyDataDisk === true) return false;
  if (state.sourceInstanceUuid !== undefined && state.sourceInstanceUuid !== null && state.sourceInstanceUuid !== '') return false;
  const quote = state.quote;
  if (!quote || !Number.isFinite(quote.gpuHourlyCny) || quote.diskDailyCny !== 0) return false;
  return Math.abs(quote.gpuHourlyCny * 1000 - plan.observed_price_mills) < 1e-6;
}

function baseResult(plan, fields = {}) {
  return {
    schema_version: SCHEMA_VERSION,
    ok: fields.ok === true,
    job_id: plan?.job_id ?? 'invalid',
    outcome: fields.outcome ?? 'unknown',
    order_state: fields.order_state ?? null,
    instance_uuid: fields.instance_uuid ?? null,
    machine_id: plan?.machine_id ?? 'invalid',
    region: plan?.region ?? 'invalid',
    image_uuid: plan?.base_image_uuid ?? null,
    paid_submission_attempted: fields.paid_submission_attempted === true,
    requires_manual_reconciliation: fields.requires_manual_reconciliation === true,
    error_code: fields.error_code ?? '',
  };
}

function emit(result) {
  process.stdout.write(JSON.stringify(result) + '\n');
  process.exitCode = result.ok ? 0 : 3;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const scriptsDir = args['--scripts-dir'];
  const jobDir = args['--job-dir'];
  const planPath = args['--plan'];
  const planDigest = args['--plan-digest'];
  const plan = await loadPlan(planPath, planDigest);
  activePlan = plan;
  const subUser = plan.sub_user === true;
  const endpoints = subUser ? SUB_USER_ENDPOINTS : MAIN_ENDPOINTS;
  const allowed = allowedEndpoints(subUser);
  const now = Date.now();
  if (now >= plan.authorization_expires_epoch_ms) throw new Blocked('authorization_expired');
  if (now >= plan.quote_expires_epoch_ms) throw new Blocked('quote_expired');
  if (now >= plan.deadline_epoch_ms) throw new Blocked('execution_deadline_reached');

  const libPath = path.join(scriptsDir, 'lib.mjs');
  let lib;
  try {
    const stat = await lstat(libPath);
    if (!stat.isFile() || stat.isSymbolicLink()) throw new Error('lib_invalid');
    lib = await import(pathToFileURL(libPath).href);
  } catch {
    throw new Blocked('library_unavailable');
  }
  for (const name of ['run', 'createApi', 'validateConfig', 'acquireLock', 'readState', 'writeJsonAtomic']) {
    if (typeof lib[name] !== 'function') throw new Blocked('library_contract_invalid');
  }

  const stopFile = path.join(jobDir, 'stop.request');
  const batchDir = path.dirname(path.dirname(planPath));
  const revokeFile = path.join(batchDir, 'revoke.request');
  const configPath = path.join(jobDir, 'config.json');
  const accountPath = path.join(jobDir, 'account.json');
  const authPath = path.join(jobDir, 'auth.txt');

  async function assertMarkers() {
    if (await exists(stopFile)) throw new Blocked('stop_request_present');
    if (await exists(revokeFile)) throw new Blocked('revocation_requested');
  }

  await assertMarkers();
  if (await exists(path.join(jobDir, 'run.lock'))) throw new Blocked('job_locked');
  let release;
  try {
    release = await lib.acquireLock(jobDir);
  } catch {
    throw new Blocked('job_locked');
  }

  let blockedCode = '';
  let lastBlocked = '';
  let runFailure = '';
  let apiFailure = '';
  let liveQuote = null;
  let createAttempted = false;
  let createRequests = 0;
  let retryBlocked = false;
  let controller;
  let timer;
  let finalState = null;
  let stateReadFailed = false;

  try {
    const originalRaw = await readBounded(configPath, MAX_JOB_FILE_BYTES);
    const originalConfig = parseJson(originalRaw, 'job_config_invalid');
    try {
      lib.validateConfig(originalConfig);
    } catch {
      throw new Blocked('job_config_invalid');
    }
    if (!configMatches(originalConfig, plan)) throw new Blocked('job_config_mismatch');

    await loadAccount(accountPath, subUser, 'job_account_mismatch');

    let priorState;
    try {
      priorState = await lib.readState(jobDir, 'state.json');
    } catch {
      throw new Blocked('job_state_unreadable');
    }
    if (priorState !== null) throw new Blocked('existing_order_state');

    let token;
    try {
      const authRaw = await readBounded(authPath, MAX_AUTH_BYTES);
      token = authRaw.toString('utf8').replace(/^\uFEFF/, '').trim();
    } catch {
      throw new Blocked('job_auth_unavailable');
    }
    if (!token || token.length > 4096 || ['null', 'undefined'].includes(token) || /[\u0000-\u001f\u007f]/.test(token)) {
      throw new Blocked('job_auth_invalid');
    }

    const runConfig = { ...originalConfig, machineIds: [plan.machine_id] };
    try {
      lib.validateConfig(runConfig);
    } catch {
      throw new Blocked('job_config_invalid');
    }

    controller = new AbortController();
    const delay = Math.max(0, plan.deadline_epoch_ms - Date.now());
    timer = setTimeout(() => controller.abort(), delay);
    timer.unref?.();

    async function checkLive() {
      if (Date.now() >= plan.authorization_expires_epoch_ms) throw new Blocked('authorization_expired');
      if (Date.now() >= plan.quote_expires_epoch_ms) throw new Blocked('quote_expired');
      if (controller.signal.aborted || Date.now() >= plan.deadline_epoch_ms) throw new Blocked('execution_deadline_reached');
      await assertMarkers();
    }

    async function verifyPlanAndToken() {
      let raw;
      try {
        raw = await readBounded(planPath, MAX_PLAN_BYTES);
      } catch {
        throw new Blocked('approval_plan_unavailable');
      }
      if (sha256(raw) !== planDigest) throw new Blocked('plan_digest_mismatch');
      let currentToken;
      try {
        currentToken = (await readBounded(authPath, MAX_AUTH_BYTES)).toString('utf8').replace(/^\uFEFF/, '').trim();
      } catch {
        throw new Blocked('job_auth_unavailable');
      }
      if (currentToken !== token) throw new Blocked('job_auth_changed');
    }

    async function guardedFetch(target, init = {}) {
      try {
        const url = String(target);
        const method = String(init.method ?? 'GET').toUpperCase();
        if (!allowed.has(url)) throw new Blocked('unexpected_endpoint');
        if (allowed.get(url) !== method) throw new Blocked('unexpected_endpoint_method');
        await checkLive();
        if (url === endpoints.quote) {
          if (liveQuote !== null) throw new Blocked('duplicate_quote_blocked');
        }
        if (url === endpoints.create) {
          if (createRequests !== 0) throw new Blocked('duplicate_post_blocked');
          if (typeof init.body !== 'string') throw new Blocked('create_payload_mismatch');
          verifyCreatePayload(init.body, plan);
          if (!liveQuote) throw new Blocked('live_quote_missing');
          if (liveQuote.mills > plan.max_hourly_cents * 10) throw new Blocked('price_above_approved_cap');
          if (liveQuote.mills !== plan.observed_price_mills) throw new Blocked('price_changed');
          let pending;
          try {
            pending = await lib.readState(jobDir, 'state.json');
          } catch {
            throw new Blocked('job_state_unreadable');
          }
          if (!pendingStateMatches(pending, plan)) throw new Blocked('pending_state_mismatch');
          const current = parseJson(await readBounded(configPath, MAX_JOB_FILE_BYTES), 'job_config_invalid');
          if (!configMatches(current, plan)) throw new Blocked('job_config_changed');
          await loadAccount(accountPath, subUser, 'job_account_changed');
          await verifyPlanAndToken();
          await checkLive();
          createRequests += 1;
          createAttempted = true;
        }
        const signal = init.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal;
        return await fetch(target, { ...init, signal });
      } catch (error) {
        if (error instanceof Blocked) lastBlocked = error.code;
        throw error;
      }
    }

    const baseApi = lib.createApi(token, runConfig, { fetchImpl: guardedFetch, subUser });
    for (const name of ['regions', 'images', 'machines', 'quote', 'create']) {
      if (typeof baseApi?.[name] !== 'function') throw new Blocked('library_contract_invalid');
    }
    const api = { ...baseApi };

    for (const name of ['regions', 'images']) {
      api[name] = async (...params) => {
        try {
          return await baseApi[name](...params);
        } catch (error) {
          if (error instanceof Blocked) {
            lastBlocked = error.code;
            throw error;
          }
          apiFailure = `${name}_read_failed`;
          throw error;
        }
      };
    }
    api.machines = async query => {
      try {
        const response = await baseApi.machines(query);
        if (!Array.isArray(response?.data?.list)) throw new Blocked('machines_response_invalid');
        for (const machine of response.data.list) {
          if (machine?.machine_id !== plan.machine_id) continue;
          const gpu = String(machine.gpu_name ?? '').replace(/\s/g, '').toLowerCase();
          const expectedGpu = plan.gpu_model.replace(/\s/g, '').toLowerCase();
          if (machine.region_sign !== plan.region_sign || gpu !== expectedGpu) throw new Blocked('machine_binding_mismatch');
        }
        return response;
      } catch (error) {
        if (error instanceof Blocked) {
          lastBlocked = error.code;
          throw error;
        }
        apiFailure = 'machines_read_failed';
        throw error;
      }
    };
    api.quote = async payload => {
      try {
        verifyPricePayload(payload, plan);
        const response = await baseApi.quote(payload);
        const parsed = parseQuoteData(response?.data);
        liveQuote = { machineId: payload.machine_id, mills: parsed.mills, hourly: parsed.hourly, disk: parsed.disk };
        return response;
      } catch (error) {
        if (error instanceof Blocked) {
          lastBlocked = error.code;
          throw error;
        }
        apiFailure = 'quote_read_failed';
        throw error;
      }
    };

    try {
      await lib.run({
        c: runConfig,
        api,
        loadState: () => lib.readState(jobDir, 'state.json'),
        saveState: state => lib.writeJsonAtomic(path.join(jobDir, 'state.json'), state),
        log: () => {},
        mode: 'buy',
        signal: controller.signal,
        sleep: async () => {
          retryBlocked = true;
          throw new Blocked('automatic_retry_blocked');
        },
        maxPolls: 1,
      });
    } catch (error) {
      if (lastBlocked) blockedCode = lastBlocked;
      else if (error instanceof Blocked && !blockedCode) blockedCode = error.code;
      else if (!blockedCode && controller?.signal.aborted) {
        const nowMs = Date.now();
        blockedCode = nowMs >= plan.authorization_expires_epoch_ms ? 'authorization_expired'
          : nowMs >= plan.quote_expires_epoch_ms ? 'quote_expired' : 'execution_deadline_reached';
      } else if (!blockedCode) runFailure = apiFailure || 'purchase_run_failed';
      if (blockedCode === 'automatic_retry_blocked' && apiFailure) blockedCode = apiFailure;
    }
    if (!blockedCode && lastBlocked) blockedCode = lastBlocked;
    try {
      finalState = await lib.readState(jobDir, 'state.json');
    } catch {
      stateReadFailed = true;
    }
  } catch (error) {
    if (error instanceof Blocked) blockedCode = error.code;
    else if (!blockedCode) blockedCode = 'adapter_internal_error';
    try {
      finalState = await lib.readState(jobDir, 'state.json');
    } catch {
      stateReadFailed = true;
    }
  } finally {
    if (timer) clearTimeout(timer);
    if (typeof release === 'function') {
      try {
        await release();
      } catch {
        // The original library lock remains the source of truth on release failure.
      }
    }
  }

  if (stateReadFailed) {
    emit(baseResult(plan, {
      outcome: 'unknown',
      paid_submission_attempted: createAttempted,
      requires_manual_reconciliation: true,
      error_code: 'job_state_unreadable',
    }));
    return;
  }
  if (blockedCode && !createAttempted) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: SAFE_ERROR.test(blockedCode) ? blockedCode : 'attempt_blocked' }));
    return;
  }
  if (blockedCode && createAttempted) {
    emit(baseResult(plan, {
      outcome: 'unknown',
      paid_submission_attempted: true,
      requires_manual_reconciliation: true,
      error_code: SAFE_ERROR.test(blockedCode) ? blockedCode : 'submission_result_uncertain',
    }));
    return;
  }
  if (finalState !== null) {
    if (!orderStateMatches(finalState, plan)) {
      emit(baseResult(plan, {
        outcome: 'unknown',
        paid_submission_attempted: createAttempted,
        requires_manual_reconciliation: true,
        error_code: 'order_state_mismatch',
      }));
      return;
    }
    if (finalState.status === 'pending') {
      if (!createAttempted) {
        emit(baseResult(plan, {
          outcome: 'unknown',
          order_state: 'pending',
          paid_submission_attempted: false,
          requires_manual_reconciliation: true,
          error_code: 'order_state_unexpected',
        }));
        return;
      }
      emit(baseResult(plan, {
        outcome: 'pending',
        order_state: 'pending',
        paid_submission_attempted: createAttempted,
        requires_manual_reconciliation: true,
        error_code: 'paid_submission_pending',
      }));
      return;
    }
    if (finalState.status === 'rejected-stock') {
      if (!createAttempted) {
        emit(baseResult(plan, {
          outcome: 'unknown',
          order_state: 'rejected-stock',
          paid_submission_attempted: false,
          requires_manual_reconciliation: true,
          error_code: 'order_state_unexpected',
        }));
        return;
      }
      emit(baseResult(plan, {
        outcome: 'rejected_stock',
        order_state: 'rejected-stock',
        paid_submission_attempted: createAttempted,
        error_code: 'stock_rejected',
      }));
      return;
    }
    if (finalState.status === 'accepted' || finalState.status === 'confirmed') {
      if (!createAttempted) {
        emit(baseResult(plan, {
          outcome: 'unknown',
          order_state: finalState.status,
          paid_submission_attempted: false,
          requires_manual_reconciliation: true,
          error_code: 'order_state_unexpected',
        }));
        return;
      }
      if (typeof finalState.instanceUuid !== 'string' || !SAFE_INSTANCE.test(finalState.instanceUuid)) {
        emit(baseResult(plan, {
          outcome: 'unknown',
          paid_submission_attempted: createAttempted,
          requires_manual_reconciliation: true,
          error_code: 'invalid_instance_uuid',
        }));
        return;
      }
      emit(baseResult(plan, {
        ok: true,
        outcome: 'completed',
        order_state: finalState.status,
        instance_uuid: finalState.instanceUuid,
        paid_submission_attempted: true,
      }));
      return;
    }
    emit(baseResult(plan, {
      outcome: 'unknown',
      paid_submission_attempted: createAttempted,
      requires_manual_reconciliation: true,
      error_code: createAttempted ? 'submission_result_uncertain' : 'order_state_unexpected',
    }));
    return;
  }
  if (createAttempted) {
    emit(baseResult(plan, {
      outcome: 'unknown',
      paid_submission_attempted: true,
      requires_manual_reconciliation: true,
      error_code: 'submission_result_uncertain',
    }));
    return;
  }
  if (runFailure) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: SAFE_ERROR.test(runFailure) ? runFailure : 'purchase_run_failed' }));
    return;
  }
  if (controller?.signal.aborted) {
    const code = Date.now() >= plan.authorization_expires_epoch_ms ? 'authorization_expired'
      : Date.now() >= plan.quote_expires_epoch_ms ? 'quote_expired' : 'execution_deadline_reached';
    emit(baseResult(plan, { outcome: 'blocked', error_code: code }));
    return;
  }
  if (liveQuote && liveQuote.mills > plan.max_hourly_cents * 10) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: 'price_above_approved_cap' }));
    return;
  }
  if (liveQuote && liveQuote.mills !== plan.observed_price_mills) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: 'price_changed' }));
    return;
  }
  if (apiFailure) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: SAFE_ERROR.test(apiFailure) ? apiFailure : 'read_failed' }));
    return;
  }
  if (retryBlocked) {
    emit(baseResult(plan, { outcome: 'blocked', error_code: 'automatic_retry_blocked' }));
    return;
  }
  emit(baseResult(plan, { outcome: 'no_purchase', error_code: 'no_matching_offer' }));
}

main().catch(error => {
  const code = error instanceof Blocked && SAFE_ERROR.test(error.code) ? error.code : 'adapter_internal_error';
  emit(baseResult(activePlan, { outcome: 'blocked', error_code: code }));
});
