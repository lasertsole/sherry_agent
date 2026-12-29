/**
 * Single source of truth for the packaged app version.
 *
 * Humans bump the version on the development branch only:
 *
 *   node scripts/version.mjs set 0.1.7
 *
 * `set` rewrites every carrier that ends up inside the installer, so the
 * webview bundle (tauri.conf.json), the Rust crate (Cargo.toml) and the
 * locked dependency graph (Cargo.lock) can never disagree:
 *
 *   <tauri dir>/tauri.conf.json
 *   <tauri dir>/Cargo.toml
 *   <tauri dir>/Cargo.lock
 *   package.json / client/package.json   (only when they already carry a version)
 *
 * `check` verifies the same set. `check --tag vX.Y.Z` additionally requires the
 * committed version to equal the release tag; CI runs it before building a tag
 * so a release can never silently ship a stale version. See VERSIONING.md.
 */
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const SEMVER = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

function die(message) {
  console.error(`version: ${message}`);
  process.exit(1);
}

function read(relative) {
  return readFileSync(join(ROOT, relative), 'utf8');
}

function write(relative, text) {
  writeFileSync(join(ROOT, relative), text);
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function findTauriDir() {
  for (const candidate of ['src-tauri', 'client/src-tauri']) {
    if (existsSync(join(ROOT, candidate, 'tauri.conf.json'))) return candidate;
  }
  return die('no tauri.conf.json under src-tauri/ or client/src-tauri/');
}

const TAURI_DIR = findTauriDir();
const CONF = `${TAURI_DIR}/tauri.conf.json`;
const CARGO = `${TAURI_DIR}/Cargo.toml`;
const LOCK = `${TAURI_DIR}/Cargo.lock`;

/** package.json carriers that already declare a version (both repos omit it). */
function packageFiles() {
  return ['package.json', 'client/package.json'].filter(file => {
    if (!existsSync(join(ROOT, file))) return false;
    try {
      return typeof JSON.parse(read(file)).version === 'string';
    } catch {
      return die(`${file} is not valid JSON`);
    }
  });
}

/** Text of the `[package]` table, from its header up to the next table header. */
function cargoPackageSection(text) {
  const start = text.indexOf('[package]');
  if (start < 0) die('Cargo.toml has no [package] section');
  const rest = text.slice(start + '[package]'.length);
  const next = rest.search(/^\[/m);
  return next === -1 ? rest : rest.slice(0, next);
}

function cargoPackageName(text) {
  const match = cargoPackageSection(text).match(/^name\s*=\s*"([^"]+)"/m);
  if (!match) die('Cargo.toml [package] has no name');
  return match[1];
}

function cargoVersion(text) {
  const match = cargoPackageSection(text).match(/^version\s*=\s*"([^"]+)"/m);
  if (!match) die('Cargo.toml [package] has no version');
  return match[1];
}

function withCargoVersion(text, version) {
  const section = cargoPackageSection(text);
  if (!/^version\s*=\s*"[^"]+"/m.test(section)) die('Cargo.toml [package] has no version line');
  const next = section.replace(/^version\s*=\s*"[^"]+"/m, `version = "${version}"`);
  return text.replace(section, next);
}

function lockVersion(text, name) {
  // Windows checkouts may rewrite Cargo.lock to CRLF (core.autocrlf=true).
  const pattern = new RegExp(`^name = "${escapeRegExp(name)}"\\r?\\nversion = "([^"]+)"`, 'm');
  const match = text.match(pattern);
  if (!match) die(`Cargo.lock has no package named ${name}`);
  return match[1];
}

function withLockVersion(text, name, version) {
  // Keep the matched line ending intact so a CRLF checkout stays byte-stable.
  const pattern = new RegExp(`(^name = "${escapeRegExp(name)}"\\r?\\nversion = ")[^"]+(")`, 'm');
  if (!pattern.test(text)) die(`Cargo.lock has no package named ${name}`);
  return text.replace(pattern, `$1${version}$2`);
}

function confVersion() {
  const data = JSON.parse(read(CONF));
  if (typeof data.version !== 'string') die(`${CONF} has no string version`);
  return data.version;
}

/** Rewrite the first top-level "version" field without reserializing the file. */
function withConfVersion(text, version) {
  const next = text.replace(/("version"\s*:\s*")[^"]*(")/, `$1${version}$2`);
  if (JSON.parse(next).version !== version) die(`could not stamp ${CONF}`);
  return next;
}

function packageVersion(file) {
  return JSON.parse(read(file)).version;
}

function withPackageVersion(text, version) {
  const next = text.replace(/("version"\s*:\s*")[^"]*(")/, `$1${version}$2`);
  if (JSON.parse(next).version !== version) die('could not stamp package.json');
  return next;
}

/** Every file that carries the packaged version, in display order. */
function carriers() {
  const cargo = read(CARGO);
  const name = cargoPackageName(cargo);
  const list = [
    { file: CONF, version: confVersion() },
    { file: CARGO, version: cargoVersion(cargo) },
    { file: LOCK, version: lockVersion(read(LOCK), name) }
  ];
  for (const file of packageFiles()) list.push({ file, version: packageVersion(file) });
  return list;
}

function check(tag) {
  const list = carriers();
  for (const { file, version } of list) console.log(`  ${file}: ${version}`);

  const versions = new Set(list.map(entry => entry.version));
  if (versions.size !== 1) die(`version carriers disagree: ${[...versions].join(', ')}`);

  const version = list[0].version;
  if (tag) {
    const tagVersion = tag.replace(/^v/, '');
    if (tagVersion !== version) {
      die(
        `tag ${tag} says ${tagVersion}, but the committed version is ${version}. ` +
          `Bump on the development branch first: node scripts/version.mjs set ${tagVersion}`
      );
    }
  }
  console.log(`version: OK (${version}${tag ? `, tag ${tag}` : ''})`);
}

function set(version) {
  if (!SEMVER.test(version)) die(`${version} is not a version (expected X.Y.Z)`);
  const cargo = read(CARGO);
  const name = cargoPackageName(cargo);
  const writes = [
    [CONF, withConfVersion(read(CONF), version)],
    [CARGO, withCargoVersion(cargo, version)],
    [LOCK, withLockVersion(read(LOCK), name, version)]
  ];
  for (const file of packageFiles()) writes.push([file, withPackageVersion(read(file), version)]);

  for (const [file, text] of writes) write(file, text);
  console.log(`version: set to ${version}`);
  check();
}

const [command, ...args] = process.argv.slice(2);

if (command === 'check') {
  const tagIndex = args.indexOf('--tag');
  const inlineTag = args.find(arg => arg.startsWith('--tag='));
  const tag = tagIndex === -1 ? inlineTag?.slice('--tag='.length) : args[tagIndex + 1];
  if ((tagIndex !== -1 || inlineTag !== undefined) && !tag) {
    die('--tag needs a value, e.g. --tag v0.1.7');
  }
  check(tag);
} else if (command === 'set') {
  const version = args.find(arg => !arg.startsWith('-'));
  if (!version) die('usage: node scripts/version.mjs set <version>');
  set(version);
} else {
  console.error('usage: node scripts/version.mjs check [--tag vX.Y.Z] | set <version>');
  process.exit(2);
}
