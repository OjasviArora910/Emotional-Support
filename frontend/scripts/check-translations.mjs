// Fails when an interface string has no Hindi translation. Run: npm run check:translations
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return files(path);
    return path.endsWith('.tsx') ? [path] : [];
  });
}

const literal = /\bt\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")/g;
const keys = new Set();
for (const path of [...files('app'), ...files('components')]) {
  for (const match of readFileSync(path, 'utf8').matchAll(literal)) {
    keys.add((match[1] ?? match[2]).replace(/\\(['"])/g, '$1'));
  }
}
// Strings passed to t() through a variable: labels held in data, and messages held in state.
const dynamic = readFileSync('scripts/dynamic-strings.json', 'utf8');
for (const key of JSON.parse(dynamic)) keys.add(key);

const { HI } = await import('../lib/translations.hi.ts');
const missing = [...keys].filter((key) => !(key in HI));
if (missing.length) {
  console.error(`${missing.length} untranslated:\n${missing.map((key) => JSON.stringify(key)).join('\n')}`);
  process.exit(1);
}
console.log(`All ${keys.size} interface strings have a Hindi translation.`);
