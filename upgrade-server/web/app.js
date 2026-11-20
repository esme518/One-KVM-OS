'use strict';
const device = document.querySelector('#device'), channel = document.querySelector('#channel');
const status = document.querySelector('#status'), container = document.querySelector('#releases');
let all = [];
function node(tag, text, className) { const e = document.createElement(tag); if (text != null) e.textContent = text; if (className) e.className = className; return e; }
function link(text, path, className) { const e = node('a', text, className); if (!/^\/releases\/[A-Za-z0-9_./+-]+$/.test(path) || path.split('/').includes('..')) throw new Error('发布链接无效'); e.href = path; return e; }
function render() {
  container.replaceChildren();
  const list = all.filter(r => (!device.value || r.device === device.value) && (!channel.value || r.channel === channel.value));
  status.textContent = list.length ? `共 ${list.length} 个版本` : '暂无匹配的固件版本。';
  for (const r of list) {
    const card = node('article', null, 'release');
    card.append(node('span', r.device, 'badge'), node('span', r.channel, 'badge'), node('h2', r.version),
      node('p', `内核 ${r.kernel} · ${r.arch} · 发布于 ${r.published_at.replace('T', ' ').replace('Z', ' UTC')}`, 'meta'),
      node('p', r.notes || '此版本未提供更新说明。', 'notes'));
    const actions = node('div', null, 'downloads');
    actions.append(link(`下载固件 · ${(r.artifact.size_bytes / 1048576).toFixed(1)} MB`, r.artifact.path, 'download'), link('版本清单', r.manifest), link('SHA256 校验文件', r.manifest.replace('manifest.json', 'sha256sums')));
    card.append(actions, node('p', 'SHA256: ' + r.artifact.sha256, 'sha')); container.append(card);
  }
}
async function refresh() {
  status.textContent = '正在获取版本…';
  try {
    const response = await fetch('/api/v1/releases', {cache:'no-store'});
    if (!response.ok) throw new Error('服务器响应异常');
    all = (await response.json()).releases;
    for (const [select, key, caption] of [[device, 'device', '所有设备'], [channel, 'channel', '所有通道']]) {
      const old = select.value; select.replaceChildren(new Option(caption, ''));
      [...new Set(all.map(r => r[key]))].sort().forEach(v => select.add(new Option(v, v))); select.value = old;
    }
    render();
  } catch (error) { status.textContent = '获取版本失败：' + error.message; }
}
device.addEventListener('change', render); channel.addEventListener('change', render);
document.querySelector('#refresh').addEventListener('click', refresh); refresh();
