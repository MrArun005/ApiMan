// Code generation: a built request as cURL, fetch, HTTPie, Go, PowerShell, Python or Java.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
// ---------- code generation ----------
export const SECRET_HEADER = /^(authorization|proxy-authorization|cookie|x-api-key|api-key|x-auth-token)$|token|secret|password|session/i;

const sq = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;
const dq = (s) => JSON.stringify(String(s));
// PowerShell single-quoted string: every quote PowerShell treats as a single quote (incl. ‘ ’ ‚ ‛) is doubled
const psq = (s) => `'${String(s).replace(/['‘’‚‛]/g, (c) => c + c)}'`;
// HTTPie request items: backslash-escape the separators (: = @) and backslashes, so names and values are sent
// literally (a value like "@/etc/passwd" must never become "read this local file").
const hie = (s) => String(s).replace(/[\\:=@]/g, (c) => `\\${c}`);
export const GENERATORS = {
  curl: { label: 'cURL', gen(w) {
    const lines = [`curl -X ${sq(w.method)} ${sq(w.url)}`];
    for (const [k, v] of w.headers) lines.push(`  -H ${sq(`${k}: ${v}`)}`);
    if (w.body.kind === 'text') lines.push(`  --data-raw ${sq(w.body.text)}`);
    // text fields use --form-string: with -F a value starting with @ or < would upload a local file
    if (w.body.kind === 'formdata') for (const f of w.body.fields) lines.push(f.file ? `  -F ${sq(`${f.key}=@${f.file.name}`)}` : `  --form-string ${sq(`${f.key}=${f.value}`)}`);
    if (w.body.kind === 'file') lines.push(`  --data-binary ${sq('@' + w.body.file.name)}`);
    return lines.join(' \\\n');
  } },
  fetch: { label: 'JavaScript fetch', gen(w) {
    const headers = w.body.kind === 'formdata' ? w.headers.filter(([k]) => k.toLowerCase() !== 'content-type') : w.headers;
    const lines = [];
    if (w.body.kind === 'formdata') {
      lines.push('const form = new FormData();');
      for (const f of w.body.fields) lines.push(f.file ? `form.append(${dq(f.key)}, fileInput.files[0]); // ${f.file.name}` : `form.append(${dq(f.key)}, ${dq(f.value)});`);
      lines.push('');
    }
    lines.push(`const response = await fetch(${dq(w.url)}, {`, `  method: ${dq(w.method)},`);
    if (headers.length) { lines.push('  headers: {'); for (const [k, v] of headers) lines.push(`    ${dq(k)}: ${dq(v)},`); lines.push('  },'); }
    if (w.method === 'GET' && w.body.kind !== 'none') lines.push('  // fetch() can\'t send a body with GET (it throws): ApiMan sends it from its local server');
    else if (w.body.kind === 'text') lines.push(`  body: ${dq(w.body.text)},`);
    else if (w.body.kind === 'formdata') lines.push('  body: form,');
    else if (w.body.kind === 'file') lines.push(`  body: file, // ${w.body.file.name}`);
    lines.push('});', 'console.log(response.status, await response.text());');
    return lines.join('\n');
  } },
  httpie: { label: 'HTTPie', gen(w) {
    const flags = w.body.kind === 'text' ? `--raw ${sq(w.body.text)} ` : w.body.kind === 'formdata' ? '--form ' : '';
    const lines = [`http ${flags}-- ${sq(w.method)} ${sq(w.url)}`]; // "--": nothing after it is read as an option (a header named "-o..." stays a header)
    for (const [k, v] of w.headers) lines.push(`  ${sq(`${hie(k)}:${hie(v)}`)}`);
    if (w.body.kind === 'formdata') for (const f of w.body.fields) lines.push(f.file ? `  ${sq(`${hie(f.key)}@${f.file.name}`)}` : `  ${sq(`${hie(f.key)}=${hie(f.value)}`)}`);
    if (w.body.kind === 'file') lines.push(`  < ${sq(w.body.file.name)}`);
    return lines.join(' \\\n');
  } },
  go: { label: 'Go net/http', gen(w) {
    const text = w.body.kind === 'text';
    return ['package main', '', 'import (', '\t"fmt"', '\t"io"', '\t"net/http"', ...(text ? ['\t"strings"'] : []), ')', '', 'func main() {',
      `\treq, err := http.NewRequest(${dq(w.method)}, ${dq(w.url)}, ${text ? `strings.NewReader(${dq(w.body.text)})` : 'nil'})`,
      '\tif err != nil {', '\t\tpanic(err)', '\t}',
      ...w.headers.map(([k, v]) => `\treq.Header.Set(${dq(k)}, ${dq(v)})`),
      ...(w.body.kind === 'formdata' || w.body.kind === 'file' ? ['\t// form-data / file bodies: build them with mime/multipart or os.Open'] : []),
      '\tres, err := http.DefaultClient.Do(req)', '\tif err != nil {', '\t\tpanic(err)', '\t}', '\tdefer res.Body.Close()',
      '\tbody, _ := io.ReadAll(res.Body)', '\tfmt.Println(res.Status)', '\tfmt.Println(string(body))', '}'].join('\n');
  } },
  powershell: { label: 'PowerShell', gen(w) {
    const lines = [];
    if (w.headers.length) lines.push('$headers = @{', ...w.headers.map(([k, v]) => `    ${psq(k)} = ${psq(v)}`), '}');
    let call = `$response = Invoke-WebRequest -Uri ${psq(w.url)} -Method ${psq(w.method)}${w.headers.length ? ' -Headers $headers' : ''}`;
    if (w.body.kind === 'text') call += ` -Body ${psq(w.body.text)}`;
    if (w.body.kind === 'file') call += ` -InFile ${psq(w.body.file.name)}`;
    if (w.body.kind === 'formdata') { lines.push('$form = @{', ...w.body.fields.map((f) => `    ${psq(f.key)} = ${f.file ? `Get-Item ${psq(f.file.name)}` : psq(f.value)}`), '}'); call += ' -Form $form'; }
    lines.push(call, '$response.StatusCode', '$response.Content');
    return lines.join('\n');
  } },
  python: { label: 'Python requests', gen(w, { timeout } = {}) {
    const lines = ['import requests', '', `url = ${dq(w.url)}`];
    const headers = w.body.kind === 'formdata' ? w.headers.filter(([k]) => k.toLowerCase() !== 'content-type') : w.headers;
    if (headers.length) lines.push('headers = {', ...headers.map(([k, v]) => `    ${dq(k)}: ${dq(v)},`), '}');
    let args = headers.length ? 'headers=headers' : '';
    const add = (a) => { args = args ? `${args}, ${a}` : a; };
    if (w.body.kind === 'text') { lines.push(`payload = ${dq(w.body.text)}`); add('data=payload.encode("utf-8")'); }
    if (w.body.kind === 'formdata') {
      lines.push('data = {', ...w.body.fields.filter((f) => !f.file).map((f) => `    ${dq(f.key)}: ${dq(f.value)},`), '}');
      lines.push('files = {', ...w.body.fields.filter((f) => f.file).map((f) => `    ${dq(f.key)}: open(${dq(f.file.name)}, "rb"),`), '}');
      add('data=data, files=files');
    }
    if (w.body.kind === 'file') { lines.push(`with open(${dq(w.body.file.name)}, "rb") as f:`, '    payload = f.read()'); add('data=payload'); }
    lines.push('', `response = requests.request(${dq(w.method)}, url, ${args ? `${args}, ` : ''}timeout=${Number(timeout) || 60})`, 'print(response.status_code)', 'print(response.text)');
    return lines.join('\n');
  } },
  java: { label: 'Java HttpClient', gen(w) {
    const body = w.body.kind === 'text' ? `HttpRequest.BodyPublishers.ofString(${dq(w.body.text)})`
      : w.body.kind === 'file' ? `HttpRequest.BodyPublishers.ofFile(Path.of(${dq(w.body.file.name)}))`
      : 'HttpRequest.BodyPublishers.noBody()';
    const lines = [
      'import java.net.URI;', 'import java.net.http.*;', ...(w.body.kind === 'file' ? ['import java.nio.file.Path;'] : []), '',
      'HttpClient client = HttpClient.newHttpClient();',
      'HttpRequest request = HttpRequest.newBuilder()',
      `        .uri(URI.create(${dq(w.url)}))`,
      ...w.headers.filter(([k]) => !/^(host|content-length|connection)$/i.test(k)).map(([k, v]) => `        .header(${dq(k)}, ${dq(v)})`),
      `        .method(${dq(w.method)}, ${body})`,
      '        .build();',
      'HttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());',
      'System.out.println(response.statusCode() + " " + response.body());',
    ];
    if (w.body.kind === 'formdata') lines.splice(3, 0, '// Multipart form data needs a helper library (for example Apache HttpClient MultipartEntityBuilder).');
    return lines.join('\n');
  } },
};
