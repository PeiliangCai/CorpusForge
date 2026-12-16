import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { copyFile, mkdir, mkdtemp, readFile, realpath, rename, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { canonicalJson, isObject, WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';

const root = fileURLToPath(new URL('../../..', import.meta.url));
const colonHelper = fileURLToPath(new URL('../examples/colon_development.py', import.meta.url));
const inspectHelper = fileURLToPath(new URL('./material-inspect.py', import.meta.url));
const publicInput = join(root, 'RegionAugmentationEngine/code/evidence/msd-colon-219/input');
const execute = promisify(execFile);
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
const readJson = async file => JSON.parse(await readFile(file, 'utf8'));
const writeJson = (file, value) => writeFile(file, `${JSON.stringify(value, null, 2)}\n`, { mode: 0o600 });
const safeId = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/u;
const t3Schema = 't3-materials-1';
const registrySchema = 'corpusforge-workbench-material-registry-1';
const recognizedMethods = new Set(['mhoa', 'mscea', 'hybrid']);
const settingLimits = { seed: [0, Number.MAX_SAFE_INTEGER], budget: [1, 100_000], population: [1, 1_000],
  controls: [3, 4_096], marginPx: [1, 4_096], maxDisplacementPx: [1, 4_096], firstCount: [1, Number.MAX_SAFE_INTEGER] };
const ctScope = /^(?:single[-_ ]axial[-_ ]slice|axial[-_ ]slice|(?:单张|单幅|单个|单)?轴位(?:\s*CT\s*)?(?:切片|图像|层面)|轴位单(?:切片|层面))$/iu;
const presentText = value => typeof value === 'string' && Boolean(value.trim());

export const colonMaterialId = 'colon_219';
export const colonFindingKey = 'example-size';
export const colonDraftDefaults = { lower: 79.30, upper: 79.32, targetCount: 2, candidateLimit: 6 };
const colon = {
  id: colonMaterialId, label: 'MSD 公开结肠 CT · colon_219', caseId: colonMaterialId, publicDraft: true,
  modality: 'CT', scope: '单张轴位切片', sourceUri: 'https://registry.opendata.aws/msd/',
  draftDefaults: colonDraftDefaults,
  defaults: { firstCount: 1, method: 'mscea', seed: 11, budget: 60, population: 10, controls: 3, marginPx: 2, maxDisplacementPx: 3 },
};

function validate(condition, code, message) {
  if (!condition) throw new WorkbenchError(422, code, message);
}

function isInside(parent, child) {
  const rel = relative(parent, child);
  return Boolean(rel && !isAbsolute(rel) && rel !== '..' && !rel.startsWith(`..${sep}`));
}

async function registeredFile(parent, name) {
  validate(presentText(name) && !name.includes('\\') && !isAbsolute(name) && !name.split('/').some(part => !part || part === '..' || part === '.'),
    'invalid_material_file', '素材文件必须使用登记目录内的相对路径。');
  const file = await realpath(join(parent, name));
  validate(isInside(parent, file) && (await stat(file)).isFile(), 'invalid_material_file', '素材文件必须位于登记目录内。');
  return file;
}

async function fileSha256(file) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
}

async function pythonJson(python, args) {
  const { stdout } = await execute(python, ['-B', ...args], { cwd: root, timeout: 45_000, maxBuffer: 8 * 1024 * 1024,
    env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1', PYTHONDONTWRITEBYTECODE: '1' } });
  return JSON.parse(stdout);
}

async function publicManifest(directory, python) {
  const parent = join(directory, 'materials');
  const publicDirectory = join(parent, 'colon_219-interpolation_window');
  const manifestPath = join(publicDirectory, 'materials.json');
  if (await stat(manifestPath).catch(() => null)) return manifestPath;
  await mkdir(parent, { recursive: true, mode: 0o700 });
  const temp = await mkdtemp(join(parent, '.colon_219-'));
  try {
    const proof = await pythonJson(python, [colonHelper, 'material', temp, 'interpolation_window']);
    const [original, provenance] = await Promise.all([readJson(join(publicInput, 'materials.json')), readJson(join(temp, 'source.json'))]);
    validate(proof.bound_slice_sha256 === provenance.slice.sha256 && provenance.case_id === colonMaterialId,
      'material_source_mismatch', '公开 CT 素材与来源清单不一致。');
    const ref = `msd://Task10_Colon/${provenance.case_id}`;
    const axial = provenance.slice.axial_index_zero_based;
    original.materials[0].t2_reference = { image_ref: `${ref}/axial/${axial}`, annotation_ref: `${ref}/label/${axial}`, cancer_type: '结肠肿瘤' };
    await writeJson(join(temp, 'materials.json'), original);
    try { await rename(temp, publicDirectory); }
    catch (error) { if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error; }
    return manifestPath;
  } finally { await rm(temp, { recursive: true, force: true }); }
}

function referenceMetadata(record, inspected) {
  const { image_ref, annotation_ref, cancer_type } = record.t2_reference;
  return { id: record.id, imageRef: image_ref, annotationRef: annotation_ref, cancerType: cancer_type,
    modality: record.modality, scope: record.scope, npzSha256: inspected.sha256, pixelSpacingMm: inspected.spacing,
    lesions: record.lesions.map(({ id, label, findings }) => ({ id, label,
      findings: Object.entries(findings).map(([key, value]) => ({ key, status: value.status, basis: value.basis })) })) };
}

async function inspectManifest(manifestPath, metadata, python) {
  const base = dirname(manifestPath), bytes = await readFile(manifestPath), manifest = JSON.parse(bytes);
  validate(manifest?.schema_version === t3Schema && Array.isArray(manifest.materials) && manifest.materials.length > 0,
    'invalid_material_manifest', '请登记包含切片的 T3 素材清单。');
  if (metadata.manifestSha256 !== undefined) validate(metadata.manifestSha256 === sha256(bytes), 'material_integrity_changed', '素材清单的 SHA-256 与登记值不符。');
  const records = await Promise.all(manifest.materials.map(async record => {
    const reference = record?.t2_reference;
    validate(isObject(reference) && ['image_ref', 'annotation_ref', 'cancer_type'].every(key => presentText(reference[key]))
      && ['annotated_axial_ct', 'synthetic'].includes(record.material_kind) && record.modality?.toUpperCase() === 'CT'
      && ctScope.test(record.scope) && Array.isArray(record.lesions) && record.lesions.length > 0,
    'invalid_material_reference', '素材须提供轴位 CT、绑定的参考影像、病灶和标注。');
    if (record.material_kind === 'annotated_axial_ct') {
      validate(presentText(record.annotation_source) && (isObject(record.provenance) || presentText(record.provenance)),
        'material_provenance_required', '带标注的 CT 素材须登记来源和标注出处。');
    }
    const slicePath = await registeredFile(base, record.slice);
    if (typeof record.provenance === 'string' && !record.provenance.includes('://') && /\.json$/iu.test(record.provenance)) {
      await registeredFile(base, record.provenance);
    }
    return { record, slicePath };
  }));
  const inspected = await pythonJson(python, [inspectHelper, manifestPath]);
  validate(sha256(await readFile(manifestPath)) === sha256(bytes), 'material_integrity_changed', '素材清单在校验期间发生了变化。');
  for (const [i, entry] of records.entries()) {
    const item = inspected[i];
    validate(item.id === entry.record.id && (!item.provenance?.slice?.sha256 || item.provenance.slice.sha256 === item.sha256),
      'material_integrity_changed', '实际切片的 SHA-256 与来源记录不符。');
    entry.provenance = item.provenance;
    entry.reference = referenceMetadata(entry.record, item);
  }
  const references = records.map(({ reference }) => reference);
  const { manifestSha256: _digest, manifest: _relativePath, ...publicMetadata } = metadata;
  return { records, view: { modality: references[0].modality, scope: references[0].scope,
    materialKind: [...new Set(records.map(({ record }) => record.material_kind))].join(', '),
    ...publicMetadata, available: true, references, reference: references[0] } };
}

function readDefaults(value) {
  if (value === undefined) return undefined;
  validate(isObject(value) && Object.entries(value).every(([key, setting]) => {
    if (key === 'method') return recognizedMethods.has(setting);
    if (!Object.hasOwn(settingLimits, key)) return false;
    const [min, max] = settingLimits[key];
    return Number.isSafeInteger(setting) && setting >= min && setting <= max;
  }), 'invalid_material_defaults', '登记的 T5 参数无效。');
  return value;
}

function cleanMetadata(entry) {
  validate(isObject(entry) && typeof entry.id === 'string' && safeId.test(entry.id) && presentText(entry.label)
    && entry.id !== colonMaterialId && presentText(entry.manifest), 'invalid_material_registry', '素材登记需提供唯一编号、名称与清单相对路径。');
  return { id: entry.id, label: entry.label.trim(), caseId: presentText(entry.caseId) ? entry.caseId.trim() : undefined,
    sourceUri: typeof entry.sourceUri === 'string' && /^https?:\/\//i.test(entry.sourceUri) ? entry.sourceUri : undefined,
    manifest: entry.manifest, manifestSha256: entry.manifestSha256, defaults: readDefaults(entry.defaults) };
}

function publicProblem(error) {
  if (error instanceof WorkbenchError) return { reason: error.code, message: error.message };
  if (error.code === 'ENOENT') return { reason: 'material_files_unavailable', message: '素材清单、影像或 Python 环境不可用。' };
  if (/ModuleNotFoundError: No module named/u.test(error.stderr ?? '')) {
    return { reason: 'material_python_dependencies_unavailable', message: '当前 Python 环境缺少 T3 所需依赖，请检查工作台 Python 配置。' };
  }
  return { reason: 'material_validation_failed', message: '素材无法通过 T3 读取，请核对切片、标注、来源清单和 Python 环境。' };
}

export async function startMaterialCatalog({ dataDir, python, materialRegistry }) {
  const entries = new Map();
  const issues = [];
  const install = async (metadata, findPath) => {
    try {
      const item = await inspectManifest(await findPath(), metadata, python);
      entries.set(metadata.id, item);
    } catch (error) {
      const { manifest: _path, manifestSha256: _digest, ...publicMetadata } = metadata;
      entries.set(metadata.id, { view: { ...publicMetadata, available: false, ...publicProblem(error) } });
    }
  };
  const loadPublic = install(colon, () => publicManifest(dataDir, python));
  if (materialRegistry) {
    try {
      const file = await realpath(resolve(materialRegistry)), parent = dirname(file), registry = await readJson(file);
      validate(registry?.schema_version === registrySchema && Array.isArray(registry.materials), 'invalid_material_registry', '无法读取素材登记簿。');
      const sources = registry.materials.map(cleanMetadata);
      validate(new Set(sources.map(record => record.id)).size === sources.length, 'duplicate_material_id', '素材登记编号重复。');
      await Promise.all(sources.map(entry => install(entry, () => registeredFile(parent, entry.manifest))));
    } catch (error) { issues.push(publicProblem(error)); }
  }
  await loadPublic;
  function get(id) {
    const entry = entries.get(id);
    if (!entry) throw new WorkbenchError(404, 'material_not_found', '找不到这一项已登记的素材。');
    if (!entry.view.available) throw new WorkbenchError(503, entry.view.reason, entry.view.message);
    return entry;
  }
  return { list: () => [...entries.values()].map(({ view }) => view).sort((a, b) => Number(Boolean(b.publicDraft)) - Number(Boolean(a.publicDraft)) || a.label.localeCompare(b.label)),
    issues, get, resolveMaterial: (id, { run } = {}) => prepareRunManifest(dataDir, get(id), run) };
}

function findEntry(entry, referenceId) {
  const registered = entry.records.find(({ reference }) => reference.id === referenceId);
  if (!registered) throw new WorkbenchError(422, 'material_reference_not_found', '该参考影像不在所选素材登记中。');
  return registered;
}

export function bindReference(entry, { referenceId, lesionId, existing, observations }) {
  const { reference, record } = findEntry(entry, referenceId);
  const lesion = record.lesions.find(lesion => lesion.id === lesionId);
  validate(Boolean(lesion), 'material_lesion_not_found', '该病灶不在所选参考影像的标注中。');
  const { lesions: _availableLesions, ...identity } = reference;
  if (existing) verifyReference(entry, identity, existing, lesion.id);
  const materialFindingKeys = { ...existing?.materialFindingKeys };
  for (const { tendencyId, findingKey } of observations) {
    validate(Object.hasOwn(lesion.findings, findingKey), 'material_finding_not_found', '该观察依据不属于所选病灶。');
    validate(!Object.hasOwn(materialFindingKeys, tendencyId) || materialFindingKeys[tendencyId] === findingKey,
      'material_finding_conflict', '这条倾向已绑定另一观察依据，请先检查当前参考配置。');
    materialFindingKeys[tendencyId] = findingKey;
  }
  return { ...identity, ...existing, lesionRef: lesion.id, materialRegistryId: entry.view.id,
    materialFindingKeys, applicableTendencyIds: [...new Set([...(existing?.applicableTendencyIds ?? []), ...observations.map(item => item.tendencyId)])] };
}

function verifyReference(entry, identity, given, lesionRef = given.lesionRef) {
  const fields = ['id', 'imageRef', 'annotationRef', 'cancerType', 'npzSha256'];
  if (fields.some(field => identity[field] !== given[field]) || (given.materialRegistryId && given.materialRegistryId !== entry.view.id)
    || identity.modality.toUpperCase() !== given.modality?.toUpperCase() || !ctScope.test(given.scope) || given.lesionRef !== lesionRef
    || canonicalJson(identity.pixelSpacingMm) !== canonicalJson(given.pixelSpacingMm)) {
    throw new WorkbenchError(409, 'material_reference_conflict', '参考影像或病灶标注与当前登记不一致。请核对现有配置。', { referenceId: given.id });
  }
}

async function prepareRunManifest(dataDir, entry, run) {
  const snapshot = run?.snapshot, references = snapshot?.confirmed_values?.references;
  validate(typeof run?.id === 'string' && safeId.test(run.id) && Array.isArray(references) && Array.isArray(snapshot.tendencies),
    'material_run_required', '请先建模，再按该次确认版本的参考影像准备素材。');
  const tendencyIds = new Set(snapshot.tendencies.map(({ id }) => id));
  const selected = references.filter(ref => ref.applicableTendencyIds.some(id => tendencyIds.has(id)) &&
    (ref.materialRegistryId === entry.view.id || !ref.materialRegistryId && entry.records.some(record => record.reference.id === ref.id)));
  validate(selected.length > 0, 'material_not_bound', '请先在本次需求中把素材绑定到选用的倾向。');
  const directory = join(dataDir, 'materials', 'runs', run.id, entry.view.id);
  const parent = dirname(directory), manifestPath = join(directory, 'materials.json');
  const files = selected.map((given, index) => {
    const { record, reference, slicePath, provenance } = findEntry(entry, given.id);
    verifyReference(entry, reference, given);
    validate(record.material_kind === (snapshot.mode === 'fixture' ? 'synthetic' : 'annotated_axial_ct'),
      'material_task_mode_mismatch', '所选 CT 素材类型与任务模式不符。');
    validate(record.lesions.some(lesion => lesion.id === given.lesionRef), 'material_lesion_not_found', '该病灶不在登记的标注中。');
    const mapped = Object.fromEntries(given.applicableTendencyIds.filter(id => tendencyIds.has(id)).flatMap(id => {
      const lesion = record.lesions.find(item => item.id === given.lesionRef);
      const key = given.materialFindingKeys?.[id] ?? id;
      const observation = Object.hasOwn(lesion.findings, key) && lesion.findings[key];
      return observation ? [[id, observation]] : [];
    }));
    const slice = `slice-${index + 1}.npz`;
    const material = { ...record, slice, provenance, lesions: record.lesions.map(lesion => ({ ...lesion,
      findings: lesion.id === given.lesionRef ? mapped : {} })) };
    return { material, slicePath, hash: reference.npzSha256, slice };
  });
  const manifest = { schema_version: t3Schema, materials: files.map(({ material }) => material) };
  const existing = await readJson(manifestPath).catch(error => { if (error.code !== 'ENOENT') throw error; return null; });
  if (!existing) {
    await mkdir(parent, { recursive: true, mode: 0o700 });
    const temp = await mkdtemp(join(parent, '.materials-'));
    try {
      await Promise.all(files.map(async ({ slicePath, slice, hash }) => {
        const target = join(temp, slice);
        await copyFile(slicePath, target);
        validate(await fileSha256(target) === hash, 'material_integrity_changed', '实际切片发生变化，请检查已登记的素材。');
      }));
      await writeJson(join(temp, 'materials.json'), manifest);
      try { await rename(temp, directory); }
      catch (error) { if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error; }
    } finally { await rm(temp, { recursive: true, force: true }); }
  }
  validate(canonicalJson(await readJson(manifestPath)) === canonicalJson(manifest), 'material_run_changed', '该运行已保存另一份素材清单。');
  await Promise.all(files.map(async ({ slice, hash }) => {
    validate(await fileSha256(join(directory, slice)) === hash, 'material_integrity_changed', '该运行留存的切片指纹已发生变化。');
  }));
  return { manifestPath, defaults: entry.view.defaults };
}
