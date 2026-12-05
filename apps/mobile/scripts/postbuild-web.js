const fs = require('fs');
const path = require('path');

const mobileDir = path.join(__dirname, '..');
const distDir = path.join(mobileDir, 'dist');
const staticDir = path.join(mobileDir, 'static');
const indexPath = path.join(distDir, 'index.html');
const NOINDEX_TAG = '<meta name="robots" content="noindex" />';

if (!fs.existsSync(indexPath)) {
  console.error(`postbuild-web: ${indexPath} not found; run expo export first`);
  process.exit(1);
}

// Static marketing pages, robots.txt, sitemap.xml, llms.txt and logos are served
// straight from the web root by nginx-web.conf.
const copied = [];
for (const entry of fs.readdirSync(staticDir, { withFileTypes: true })) {
  if (!entry.isFile()) continue;
  fs.copyFileSync(path.join(staticDir, entry.name), path.join(distDir, entry.name));
  copied.push(entry.name);
}
console.log(`postbuild-web: copied ${copied.length} static files: ${copied.join(', ')}`);

// index.html is the SPA fallback for every unknown path, so it must not be indexed.
// The landing page at "/" is static/landing.html and stays indexable.
const html = fs.readFileSync(indexPath, 'utf8');
if (html.includes('name="robots"')) {
  console.log('postbuild-web: index.html already has a robots meta tag');
} else if (!html.includes('<head>')) {
  console.error('postbuild-web: no <head> in index.html; cannot add noindex');
  process.exit(1);
} else {
  fs.writeFileSync(indexPath, html.replace('<head>', `<head>\n    ${NOINDEX_TAG}`));
  console.log('postbuild-web: added noindex to index.html');
}
