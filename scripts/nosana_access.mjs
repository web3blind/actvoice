// Operator-side only. Private material must remain outside the repository.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash, createPrivateKey, createPublicKey, generateKeyPairSync,
  privateDecrypt, randomBytes, constants } from 'node:crypto';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const fail = () => { throw new Error('Operator state or bootstrap rejected'); };
function outsideRepo(input) {
  if (typeof input !== 'string' || !path.isAbsolute(input)) fail();
  const target = path.resolve(input);
  if (target === repo || target.startsWith(repo + path.sep)) fail();
  for (let current = target; current !== path.dirname(current); current = path.dirname(current)) {
    if (fs.existsSync(current) && fs.lstatSync(current).isSymbolicLink()) fail();
  }
  return target;
}
function secureState(input) {
  const dir = outsideRepo(input), st = fs.lstatSync(dir);
  if (!st.isDirectory() || (st.mode & 0o777) !== 0o700 || st.uid !== process.getuid()) fail();
  for (const name of ['private-key.pem', 'public-key.pem', 'state.json']) {
    const s = fs.lstatSync(path.join(dir, name));
    if (!s.isFile() || s.isSymbolicLink() || s.nlink !== 1 || (s.mode & 0o777) !== 0o600 || s.uid !== process.getuid()) fail();
  }
  return dir;
}
const fingerprint = key => createHash('sha256').update(createPublicKey(key).export({ type:'spki', format:'der' })).digest('hex');
export function initialize(input) {
  const dir = outsideRepo(input);
  fs.mkdirSync(dir, {mode:0o700}); // exclusive: existing state is never overwritten
  const { privateKey, publicKey } = generateKeyPairSync('rsa', {modulusLength:3072,
    privateKeyEncoding:{type:'pkcs8', format:'pem'}, publicKeyEncoding:{type:'spki', format:'pem'}});
  const metadata = {scheme:'RSA-OAEP-SHA256', attempt:randomBytes(16).toString('hex'), keyfingerprint:fingerprint(privateKey)};
  for (const [name, value] of [['private-key.pem',privateKey], ['public-key.pem',publicKey], ['state.json', JSON.stringify(metadata)+'\n']]) {
    fs.writeFileSync(path.join(dir,name), value, {mode:0o600, flag:'wx'});
  }
  return {...metadata, publicKeyFile:path.join(dir,'public-key.pem')};
}
export function storeEnvelope(input, envelope) {
  const dir = secureState(input), metadata = JSON.parse(fs.readFileSync(path.join(dir,'state.json'),'utf8'));
  const key = createPrivateKey(fs.readFileSync(path.join(dir,'private-key.pem')));
  if (key.asymmetricKeyType !== 'rsa' || key.asymmetricKeyDetails.modulusLength < 2048) fail();
  const keys = Object.keys(envelope).sort().join(',');
  if (keys !== 'attempt,ciphertext,keyfingerprint,scheme' || envelope.scheme !== 'RSA-OAEP-SHA256' ||
      !/^[0-9a-f]{32}$/.test(metadata.attempt) || envelope.attempt !== metadata.attempt ||
      envelope.keyfingerprint !== fingerprint(key) || envelope.keyfingerprint !== metadata.keyfingerprint ||
      typeof envelope.ciphertext !== 'string' || envelope.ciphertext.length > 1024) fail();
  const ciphertext = Buffer.from(envelope.ciphertext,'base64');
  if (ciphertext.toString('base64') !== envelope.ciphertext) fail();
  const token = privateDecrypt({key, padding:constants.RSA_PKCS1_OAEP_PADDING, oaepHash:'sha256',
    oaepLabel:Buffer.from('ACTVOICE-BOOTSTRAP-v1:'+metadata.attempt)}, ciphertext);
  if (!/^[A-Za-z0-9_-]{43}$/.test(token.toString('utf8')) || token.length !== 43) fail();
  const target = path.join(dir,'service-token');
  fs.writeFileSync(target, token, {mode:0o600, flag:'wx'});
  token.fill(0);
  return target;
}
export async function fetchBootstrap(input, endpoint) {
  secureState(input);
  if (typeof endpoint !== 'string' || /[\\\\?#\s]/.test(endpoint)) fail();
  const url = new URL(endpoint);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash ||
      url.pathname !== '/bootstrap') fail();
  const signal = AbortSignal.timeout(15000);
  const response = await fetch(url, {redirect:'error', signal});
  if (!response.ok || !response.body) fail();
  const chunks = []; let size = 0;
  for await (const chunk of response.body) {
    size += chunk.length;
    if (size > 4096) { await response.body.cancel().catch(()=>{}); fail(); }
    chunks.push(chunk);
  }
  signal.throwIfAborted();
  return storeEnvelope(input, JSON.parse(Buffer.concat(chunks).toString('utf8')));
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const [command, state, endpoint, ...rest] = process.argv.slice(2);
    if (!state || rest.length || (command === 'init' && endpoint)) fail();
    if (command === 'init') console.log(JSON.stringify(initialize(state)));
    else if (command === 'fetch' && endpoint) console.log(JSON.stringify({tokenFile:await fetchBootstrap(state,endpoint)}));
    else fail();
  } catch { console.error('ActVoice access operation failed; no credentials printed.'); process.exitCode = 1; }
}
