// Pod Downloader V1 — frontend polos (fetch API)
let batchItems = [];

document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  document.querySelectorAll('.pane').forEach(x => x.classList.remove('active'));
  b.classList.add('active');
  document.getElementById('tab-' + b.dataset.tab).classList.add('active');
  if (b.dataset.tab === 'settings') loadSettings();
  if (b.dataset.tab === 'download' || b.dataset.tab === 'batch') loadActivityLogs();
}));

function fmtBytes(n){ if(!n) return '0 B'; const u=['B','KB','MB','GB','TB']; let i=0; while(n>=1024&&i<u.length-1){n/=1024;i++;} return n.toFixed(1)+' '+u[i]; }
function fmtEta(s){ if(!s) return '-'; return Math.floor(s/60)+' mnt '+ (s%60) +' dtk'; }
async function api(path, opts={}){ const r = await fetch(path, {headers:{'Content-Type':'application/json'}, ...opts}); return r.json(); }

const STATUS_LABEL = {queued:'Menunggu', testing:'Menguji koneksi…', downloading:'Download', paused:'Jeda', completed:'Selesai', failed:'Gagal', cancelled:'Dibatalkan'};
function jobRow(j){
  const pct = j.progress || 0;
  const btns = j.status==='downloading'
    ? `<button onclick="jobAction('${j.id}','pause')">Pause</button> <button onclick="jobAction('${j.id}','cancel')">Cancel</button>`
    : j.status==='testing' ? `<button onclick="jobAction('${j.id}','cancel')">Cancel</button>`
    : j.status==='paused' ? `<button onclick="jobAction('${j.id}','resume')">Resume</button> <button onclick="jobAction('${j.id}','cancel')">Cancel</button>`
    : j.status==='failed' ? `<button onclick="jobAction('${j.id}','retry')">Retry</button>` : '';
  return `<tr><td><b>${j.name}</b><br><span class="small">${j.dest_file}</span><br><span class="small">${j.type} · ${j.source} · ${STATUS_LABEL[j.status]||j.status}</span>${j.error?`<br><span style="color:#ffb4b4">${j.error}</span>`:''}</td>
  <td style="min-width:180px"><div class="bar"><i style="width:${pct}%"></i></div>${pct}% · ${fmtBytes(j.downloaded)} / ${j.total?fmtBytes(j.total):'?'}<br><span class="small">${fmtBytes(j.speed)}/dtk · ETA ${fmtEta(j.eta)}</span></td>
  <td>${btns}</td></tr>`;
}
async function jobAction(id, act){ await api(`/api/downloads/${id}/${act}`, {method:'POST'}); refreshAll(); }

function fmtUptime(s){ if(!s && s!==0) return '-'; const h=Math.floor(s/3600), m=Math.floor(s%3600/60); return h>0 ? `${h} jam ${m} mnt` : `${m} mnt`; }
async function refreshDashboard(){
  try{
    const d = await api('/api/dashboard');
    const p = d.pod, g = p.gpu, t = p.torch;
    document.getElementById('podStatus').innerHTML =
      `<div class="kv">`+
      `<div><b>Hostname:</b> ${p.hostname}</div><div><b>OS:</b> ${p.os}</div>`+
      `<div><b>GPU:</b> ${g.name}</div><div><b>VRAM:</b> ${g.vram_used} / ${g.vram_total}</div>`+
      `<div><b>Driver NVIDIA:</b> ${g.driver_version}</div><div><b>CUDA (nvidia-smi):</b> ${g.cuda_version}</div>`+
      `<div><b>Suhu GPU:</b> ${g.temperature}</div><div><b>Utilisasi GPU:</b> ${g.utilization}</div>`+
      `<div><b>PyTorch:</b> ${t.available ? t.version : 'tidak terinstal'}</div><div><b>CUDA (torch):</b> ${t.cuda_version}</div>`+
      `<div><b>cuDNN:</b> ${t.cudnn_version}</div><div><b>CUDA tersedia (torch):</b> ${t.cuda_available ? 'Ya' : 'Tidak'}${t.device_name && t.device_name!=='-' ? ' — '+t.device_name : ''}</div>`+
      `<div><b>Python:</b> ${p.python_version}</div><div><b>CPU:</b> ${p.cpu_model} (${p.cpu_count} core, ${p.cpu_percent}%)</div>`+
      `<div><b>RAM:</b> ${p.ram_used} / ${p.ram_total} (${p.ram_percent}%)</div><div><b>Disk ${p.disk_path}:</b> ${p.disk_used} / ${p.disk_total} (sisa ${p.disk_free})</div>`+
      `<div><b>Uptime aplikasi:</b> ${fmtUptime(p.uptime_seconds)}</div><div><b>Uptime sistem:</b> ${fmtUptime(p.system_uptime_seconds)}</div>`+
      `</div>`;
    const c = d.comfyui;
    document.getElementById('comfyStatus').innerHTML =
      `Status: <b>${c.running ? 'Running' : 'Stopped'}</b> (port ${c.port})<br>`+
      `Terinstal: ${c.installed ? 'Ya' : 'Tidak'}<br><span class="small">${c.base_path}</span>`;
    renderPrereq(d.prereq);
    loadComfyLogs();
    const all = await api('/api/downloads');
    document.getElementById('allDownloads').innerHTML = all.length ? `<table>${all.map(jobRow).join('')}</table>` : 'Belum ada download.';
  }catch(e){ /* abaikan saat server restart */ }
}
async function loadComfyLogs(){
  try{
    const r = await api('/api/comfyui/logs?lines=200');
    const el = document.getElementById('comfyLogs');
    el.textContent = r.exists ? (r.lines.join('\n') || '(log kosong)') : (r.message || 'Log belum tersedia.');
    document.getElementById('logMsg').textContent = r.exists && r.source ? 'Sumber: ' + r.source : '';
    el.scrollTop = el.scrollHeight;
  }catch(e){ /* abaikan */ }
}
async function clearComfyLogs(){
  const r = await api('/api/comfyui/logs/clear', {method:'POST'});
  document.getElementById('logMsg').textContent = r.message || '';
  loadComfyLogs();
}
const PREREQ_LABEL = {ok:'OK', missing:'Belum ada', downloading:'Mengunduh…', failed:'Gagal', warning:'Perhatian', checking:'Memeriksa…'};
function renderPrereq(pr){
  const el = document.getElementById('prereqList');
  if (!el) return;
  if (!pr || !pr.items || !pr.items.length){
    el.innerHTML = pr && pr.running ? 'Memeriksa kebutuhan dasar…' : 'Belum diperiksa.';
    return;
  }
  el.innerHTML = `<table>${pr.items.map(it=>`<tr><td><b>${it.name}</b><br><span class="small">${it.detail||''}</span></td><td>${PREREQ_LABEL[it.status]||it.status}</td></tr>`).join('')}</table>` +
    `<p class="small">${pr.running ? 'Memeriksa…' : ''}${pr.checked_at ? 'Terakhir diperiksa: ' + pr.checked_at : ''}${pr.auto_install === false ? ' · Mode check-only (auto-install hanya aktif di RunPod)' : ''}</p>`;
}
async function checkPrereq(){
  const r = await api('/api/prereq/check', {method:'POST'});
  document.getElementById('prereqMsg').textContent = r.message || '';
  refreshDashboard();
}

async function refreshAll(){ refreshDashboard(); loadActivityLogs(); }

async function loadActivityLogs(){
  try{
    const items = await api('/api/activity');
    const text = items.length ? items.map(a=>`${a.time} — ${a.text}`).join('\n') : 'Belum ada aktivitas.';
    const s = document.getElementById('singleLogs'); if (s) s.textContent = text;
    const b = document.getElementById('batchLogs'); if (b) b.textContent = text;
  }catch(e){ /* abaikan */ }
}

async function startSingle(){
  const body = {url: document.getElementById('dlUrl').value, name: document.getElementById('dlName').value,
    filename: document.getElementById('dlFilename').value, type: document.getElementById('dlType').value,
    dest_path: document.getElementById('dlDest').value, use_token: document.getElementById('dlToken').checked,
    mode: document.getElementById('dlMode').value};
  const r = await api('/api/downloads/single', {method:'POST', body: JSON.stringify(body)});
  document.getElementById('dlMsg').textContent = r.ok ? 'Download dimulai: ' + r.job.name : 'Gagal: ' + (r.message||'');
  refreshAll();
}
async function comfyAction(a){
  const r = await api('/api/comfyui/'+a, {method:'POST'});
  document.getElementById('comfyMsg').textContent = r.message || '';
  refreshDashboard();
}
function loadBatchFile(ev){
  const f = ev.target.files[0]; if(!f) return;
  const rd = new FileReader(); rd.onload = ()=>{ document.getElementById('batchText').value = rd.result; };
  rd.readAsText(f);
}
async function parseBatch(){
  const text = document.getElementById('batchText').value;
  const r = await api('/api/batch/parse', {method:'POST', body: JSON.stringify({text})});
  batchItems = r.items || [];
  document.getElementById('batchMsg').textContent = `Ditemukan ${r.total} item, ${r.valid} valid.`;
  document.getElementById('batchStartBtn').disabled = !r.valid;
  document.getElementById('batchPreview').innerHTML = batchItems.length ? `<table><tr><th></th><th>Nama</th><th>Link</th><th>Tujuan</th><th>Status</th></tr>` +
    batchItems.map((it,i)=>`<tr class="${it.valid?'':'invalid'}"><td><input type="checkbox" data-i="${i}" ${it.valid?'checked':''} ${it.valid?'':'disabled'}></td><td>${it.name||'-'}</td><td class="small">${it.url||'-'}</td><td class="small">${it.dest_file||it.dest_path||'-'}</td><td>${it.valid ? (it.exists?'Sudah ada':'OK') : it.reason}</td></tr>`).join('') + `</table>` : 'Tidak ada item.';
}
async function startBatch(){
  const mode = document.getElementById('batchMode').value;
  const checked = [...document.querySelectorAll('#batchPreview input[type=checkbox]:checked')].map(c=>batchItems[+c.dataset.i]);
  const r = await api('/api/batch/start', {method:'POST', body: JSON.stringify({items: checked, mode})});
  document.getElementById('batchMsg').textContent = r.ok ? `Batch dimulai: ${r.started.length} item.` : 'Gagal memulai batch.';
  refreshAll();
}
async function loadSettings(){
  const s = await api('/api/settings');
  document.getElementById('setHf').value = s.huggingface_token || '';
  document.getElementById('setCivitai').value = s.civitai_token || '';
  document.getElementById('setGh').value = s.github_token || '';
  document.getElementById('setBase').value = s.comfyui_base_path || '';
  document.getElementById('setPort').value = s.comfyui_port || 8188;
  document.getElementById('mapping').innerHTML = Object.entries(s.folder_mapping).map(([k,v])=>`<label>${k}</label><input data-map="${k}" value="${v}">`).join('');
}
async function saveSettings(){
  const mapping = {};
  document.querySelectorAll('#mapping input').forEach(i=> mapping[i.dataset.map]=i.value);
  const body = {comfyui_base_path: document.getElementById('setBase').value,
    comfyui_port: +document.getElementById('setPort').value,
    huggingface_token: document.getElementById('setHf').value,
    civitai_token: document.getElementById('setCivitai').value,
    github_token: document.getElementById('setGh').value,
    folder_mapping: mapping};
  const r = await api('/api/settings', {method:'POST', body: JSON.stringify(body)});
  document.getElementById('setMsg').textContent = 'Settings disimpan. Token tampil sebagai ' + (r.huggingface_token||'(kosong)');
}
async function testToken(provider){
  const r = await api('/api/settings/test-token', {method:'POST', body: JSON.stringify({provider})});
  document.getElementById('tokenMsg').textContent = r.message;
}
refreshDashboard();
loadActivityLogs();
setInterval(()=>{ refreshDashboard(); loadActivityLogs(); }, 5000);
loadSettings();
