import { createGunzip } from 'node:zlib';

const MiB = 1024 * 1024;
const MAX_ARCHIVE_BYTES = 128 * MiB;
const MAX_TOTAL_EXPANDED_BYTES = 256 * MiB;
const MAX_ENTRIES = 4096;
const BLOCK_BYTES = 512;
const decoder = new TextDecoder('utf-8', { fatal: true });

export class EvidenceInputError extends Error {
  constructor(code, message, entry) {
    super(message);
    this.code = code;
    this.entry = entry;
  }
}

function archiveError(message) {
  return new EvidenceInputError('invalid_archive', message);
}

export function utf8(bytes, entry) {
  try {
    return decoder.decode(bytes);
  } catch {
    throw new EvidenceInputError('invalid_utf8', '文件必须使用有效 UTF-8 编码。', entry);
  }
}

export function safeArchivePath(path) {
  if (typeof path !== 'string' || !path || /[\\\x00-\x1f\x7f]/u.test(path) || path.startsWith('/')) return null;
  const normalized = path.replace(/^(?:\.\/)+/u, '').replace(/\/$/u, '');
  if (!normalized || /^[A-Za-z]:/u.test(normalized) || normalized.split('/').some(part => !part || part === '.' || part === '..')) return null;
  return normalized;
}

function headerString(header, start, end) {
  const field = header.subarray(start, end);
  const nul = field.indexOf(0);
  return field.subarray(0, nul < 0 ? field.length : nul);
}

function headerInteger(header, start, end) {
  const value = headerString(header, start, end).toString('latin1').trim();
  if (!/^[0-7]+$/u.test(value)) throw archiveError('TAR 文件头的数值无效。');
  return Number.parseInt(value, 8);
}

function readTar(tar) {
  const entries = new Map();
  const paths = new Set();
  let offset = 0;
  while (offset + BLOCK_BYTES <= tar.length) {
    const header = tar.subarray(offset, offset + BLOCK_BYTES);
    if (header.every(byte => byte === 0)) {
      const tail = tar.subarray(offset + BLOCK_BYTES);
      if (tail.length < BLOCK_BYTES || tail.some(byte => byte !== 0)) throw archiveError('TAR 文件尾不完整。');
      return entries;
    }
    const checksum = header.reduce((sum, byte, index) => sum + (index >= 148 && index < 156 ? 32 : byte), 0);
    if (headerInteger(header, 148, 156) !== checksum) throw archiveError('TAR 文件头校验失败。');
    const type = header[156];
    if (type !== 0 && type !== 48 && type !== 53) throw archiveError('TAR 只接受普通文件和目录。');
    const name = utf8(headerString(header, 0, 100), 'tar-header');
    const posixFormat = header.subarray(257, 263).equals(Buffer.from('ustar\0'));
    const prefix = posixFormat ? utf8(headerString(header, 345, 500), 'tar-header') : '';
    const rawPath = prefix ? `${prefix}/${name}` : name;
    const path = type === 53 && (rawPath === '.' || rawPath === './') ? '.' : safeArchivePath(rawPath);
    if (!path || paths.has(path) || (type !== 53 && rawPath.endsWith('/'))) throw archiveError('TAR 成员路径不安全或重复。');
    paths.add(path);
    if (paths.size > MAX_ENTRIES) throw new EvidenceInputError('archive_limit', 'TAR 成员数超出导入上限。');
    const size = headerInteger(header, 124, 136);
    if (type === 53 && size !== 0) throw archiveError('TAR 目录包含无效数据。');
    offset += BLOCK_BYTES;
    const paddedSize = Math.ceil(size / BLOCK_BYTES) * BLOCK_BYTES;
    if (offset + paddedSize > tar.length) throw archiveError('TAR 成员数据不完整。');
    if (type !== 53) entries.set(path, tar.subarray(offset, offset + size));
    offset += paddedSize;
  }
  throw archiveError('TAR 缺少结束块。');
}

export function makeArchiveBudget() {
  return { remainingBytes: MAX_TOTAL_EXPANDED_BYTES };
}

export async function openArchive(bytes, budget) {
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 2 || bytes[0] !== 0x1f || bytes[1] !== 0x8b) {
    throw archiveError('需要 T1 导出的 .tar.gz 保留结果包。');
  }
  if (bytes.byteLength > MAX_ARCHIVE_BYTES || budget.remainingBytes <= 0) {
    throw new EvidenceInputError('archive_limit', '归档大小超出导入上限。');
  }
  const decompressor = createGunzip();
  const chunks = [];
  let expandedBytes = 0;
  try {
    decompressor.end(bytes);
    for await (const chunk of decompressor) {
      expandedBytes += chunk.length;
      budget.remainingBytes -= chunk.length;
      if (expandedBytes > MAX_ARCHIVE_BYTES || budget.remainingBytes < 0) throw new EvidenceInputError('archive_limit', '归档解压后超出导入上限。');
      chunks.push(chunk);
    }
  } catch (error) {
    if (error instanceof EvidenceInputError) throw error;
    throw archiveError('无法读取 gzip 归档。');
  }
  return readTar(Buffer.concat(chunks, expandedBytes));
}

export function manifestPath(entries) {
  if (entries.has('manifest.json')) return 'manifest.json';
  const candidates = [...entries.keys()].filter(name => name.endsWith('/manifest.json'));
  if (candidates.length !== 1) throw new EvidenceInputError('manifest_missing', '需要一份可明确定位的 manifest.json。');
  return candidates[0];
}
