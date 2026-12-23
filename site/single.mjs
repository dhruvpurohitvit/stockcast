// Put the whole page in one file, for sharing without a server.
import { readFileSync as read, writeFileSync } from 'node:fs';
const code = (f) => read(f, 'utf8').replaceAll('</script', '<\\/script');
let html = read('index.html', 'utf8').replace('<link rel="stylesheet" href="style.css">', () => `<style>${read('style.css', 'utf8')}</style>`);
for (const f of ['data.js', 'app.js']) html = html.replace(`<script src="${f}"></script>`, () => `<script>${code(f)}</script>`);
writeFileSync('stockcast-demo.html', html);
