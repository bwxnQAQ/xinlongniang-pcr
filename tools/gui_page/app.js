// 新龙娘pcr 的界面。后台是 tools/gui.py；这里只管把选项画出来、把点了什么告诉后台、把后台说的显示出来。
const T = new URLSearchParams(location.search).get('t') || '';
const $ = id => document.getElementById(id);
let next = 0, running = false, wasRunning = false, gone = false, miss = 0;
let menu = null, queue = [], lastQ = '';
const DLG = {done: null};

// ---- 和后台说话 ----
async function api(path, body){
  const r = await fetch(path + (path.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(T), body === undefined ? {} :
    {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  return r.json();
}
function esc(s){ return String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c])); }

// ---- 窗口大小：一直是 340×450，页面不量、不改（2026-12-04 用户定：固定大小；12-06 加了「扫描角色和练度」一栏，高度跟着改成全部收起时刚好不用滚）----
// 大小只在后台定（tools/gui.py 的 WINDOW_SIZE）。下拉栏打开、首次设置那一栏出来、多排几个公会、跑起来上面多出几行，
// 都不撑大窗口：左边那一栏在窗口里上下滚。

// ---- 页面里自己的提示框 ----
function dlgClose(v){ const d = DLG.done; DLG.done = null; $('dlg').hidden = true; if (d) d.call(null, !!v); }
function dlgOpen(text, both){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);
    $('dlgmsg').textContent = String(text == null ? '' : text);
    $('dlgno').style.display = both ? '' : 'none';
    DLG.done = res;
    $('dlg').hidden = false;
    $('dlgmsg').scrollTop = 0;
    setTimeout(() => { try { $(both ? 'dlgno' : 'dlgok').focus(); } catch (e) {} }, 0);
  });
}
const askBox = text => dlgOpen(text, true);
const tellBox = text => dlgOpen(text, false);
// 好几个选项的提示框：choices 从左到右排在「取消」后面，primary 是主按钮（默认第一个）。返回点的是第几个；取消、按 Esc 返回 -1。
// 删东西的（danger）：按钮是红的，primary 给 -1，默认停在「取消」上，按回车不会删
function pickBox(text, choices, primary = 0, danger = false){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);
    const row = $('dlgbtn'), keep = row.innerHTML;
    const done = i => { row.innerHTML = keep; DLG.done = null; $('dlg').hidden = true; res(i); };
    $('dlgmsg').textContent = String(text == null ? '' : text);
    row.innerHTML = '<button class="ghost" data-i="-1">取消</button>' +
      choices.map((c, i) => '<button class="' + (danger ? 'danger' : i === primary ? 'primary' : 'ghost') + '" data-i="' + i + '">' + esc(c) + '</button>').join('');
    row.querySelectorAll('button').forEach(b => { b.onclick = () => done(Number(b.dataset.i)); });
    DLG.done = v => done(v ? primary : -1);
    $('dlg').hidden = false;
    $('dlgmsg').scrollTop = 0;
    setTimeout(() => { try { row.querySelector('button[data-i="' + primary + '"]').focus(); } catch (e) {} }, 0);
  });
}
// 填一个名字的提示框（新建、改名练度用）：按「确定」或回车返回填的字，取消、按 Esc 返回 null
function promptBox(text, value, max){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);
    const msg = $('dlgmsg');
    msg.textContent = String(text == null ? '' : text);
    const inp = document.createElement('input');
    inp.id = 'dlginp'; inp.value = value || ''; inp.maxLength = max || 16; inp.autocomplete = 'off';
    inp.onkeydown = e => { if (e.key === 'Enter'){ e.preventDefault(); dlgClose(true); } };
    msg.appendChild(inp);
    $('dlgno').style.display = '';
    DLG.done = ok => res(ok ? inp.value.trim() : null);
    $('dlg').hidden = false;
    setTimeout(() => { try { inp.focus(); inp.select(); } catch (e) {} }, 0);
  });
}
// 从一列里点一个的提示框（开始迷宫时选练度用）：一行一个，点哪个就是哪个；primary 是默认的那个（回车选它）。取消、按 Esc 返回 -1
function listBox(text, choices, primary = 0){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);
    const row = $('dlgbtn'), keep = row.innerHTML, msg = $('dlgmsg');
    const done = i => { row.innerHTML = keep; DLG.done = null; $('dlg').hidden = true; res(i); };
    msg.textContent = String(text == null ? '' : text);
    const list = document.createElement('div');
    list.className = 'dlglist';
    choices.forEach((c, i) => {
      const b = document.createElement('button');
      b.className = i === primary ? 'primary' : 'ghost';
      b.textContent = c;
      b.onclick = () => done(i);
      list.appendChild(b);
    });
    msg.appendChild(list);
    row.innerHTML = '<button class="ghost">取消</button>';
    row.querySelector('button').onclick = () => done(-1);
    DLG.done = v => done(v ? primary : -1);
    $('dlg').hidden = false;
    msg.scrollTop = 0;
    setTimeout(() => { try { list.children[primary].focus(); } catch (e) {} }, 0);
  });
}
document.addEventListener('keydown', e => {
  if ($('dlg').hidden) return;
  if (e.key === 'Escape'){ e.preventDefault(); dlgClose(false); }
  else if (e.key === 'Tab'){ const a = $('dlgno'), b = $('dlgok'); if (!a || !b) return; e.preventDefault(); (document.activeElement === b && a.style.display !== 'none' ? a : b).focus(); }
}, true);

// ---- 最上面那一栏：黎明界迷宫 ----
function spec(key){ return menu.maze.specs.find(s => s.key === key); }
function checkHtml(s, cls){
  return '<label' + (cls ? ' class="' + cls + '"' : '') + ' title="' + esc(s.note || '') + '"><input type="checkbox" id="o_' + s.key + '"' + (s.value ? ' checked' : '') + '> ' + esc(s.label) + '</label>';
}
function numberHtml(s, extra){
  return '<label title="' + esc(s.note || '') + '">' + esc(s.label) + ' <input type="number" class="wide" id="o_' + s.key + '" min="' + s.lo + '" max="' + s.hi + '" value="' + s.value + '"' + (extra || '') + '></label>';
}
function choiceHtml(s, extra){
  return '<label title="' + esc(s.note || '') + '">' + esc(s.label) + ' <select id="o_' + s.key + '"' + (extra || '') + '>' +
    (s.choices || []).map(c => '<option' + (c === s.value ? ' selected' : '') + '>' + esc(c) + '</option>').join('') + '</select></label>';
}
// 性能档位那一行下面的换算（2026-12-04 用户要的）：按现在选的档位和填的秒数，换到别的档位要想几秒才算得差不多一样细。
// 只写两行关系：第一行是判断时间，第二行是首领判断时间
function perfNote(){
  const el = $('perfnote'), p = spec('perf');
  if (!el || !p) return;
  const eq = p.equiv || {}, lv = ($('o_perf') || {}).value || p.value, f = eq[lv] || 1;
  const fmt = v => (v >= 10 ? Math.round(v) : Math.round(v * 10) / 10) + ' 秒';
  const line = t => ['低', '中', '高'].map(k => k + '性能 ' + fmt(t / f * (eq[k] || 1))).join(' ≈ ');
  const t = Number(($('o_think') || {}).value) || 5, b = Number(($('o_boss_think') || {}).value) || 30;
  el.innerHTML = '<div>' + esc(line(t)) + '</div><div>' + esc(line(b)) + '</div>';     // 两行：判断时间、首领判断时间各一行（15:58 用户定：不要前面的说明字）
}
function drawQueue(){
  const opts = g => menu.maze.guilds.map(n => '<option' + (n === g ? ' selected' : '') + '>' + esc(n) + '</option>').join('');
  $('queue').innerHTML = queue.map(([g, n], i) =>
    '<div class="qrow"><span>' + (i + 1) + '.</span><select onchange="queueSet(' + i + ',0,this.value)">' + opts(g) + '</select>' +
    '<span>打</span><input type="number" min="1" max="50" value="' + n + '" onchange="queueSet(' + i + ',1,this.value)"><span>局</span>' +
    '<button title="去掉这一行" onclick="queueDrop(' + i + ')"' + (queue.length < 2 ? ' disabled' : '') + '>×</button></div>').join('') +
    '<button class="qadd" onclick="queueAdd()">＋ 再排一个公会</button><span class="qsum">一共 ' + queue.reduce((a, r) => a + r[1], 0) + ' 局</span>';
}
function queueSet(i, col, v){ queue[i][col] = col ? Math.min(50, Math.max(1, parseInt(v, 10) || 1)) : v; drawQueue(); savePrefsSoon(); }
function queueDrop(i){ if (queue.length > 1){ queue.splice(i, 1); drawQueue(); savePrefsSoon(); } }
function queueAdd(){ queue.push([menu.maze.guilds[0], 1]); drawQueue(); savePrefsSoon(); }
// 选项一改就记下（性能档位、判断时间这些，下次打开还是上次选的；2026-12-04 16:01 用户要的）。「使用门票」「接着打」不记，后台会去掉
let prefsTimer = 0;
function savePrefsSoon(){ clearTimeout(prefsTimer); prefsTimer = setTimeout(() => { api('/api/prefs', {opts: mazeOpts(false)}).catch(() => {}); }, 400); }
function drawHero(){
  const m = menu.maze, hero = $('hero');
  queue = spec('queue').value.map(r => [r[0], r[1]]);
  const old = hero.querySelector('details.adv');
  // 「使用门票」下面是「到多少分才结算」；「更多选项」分三类（2026-12-07 02:07 用户定）：
  // 基础选项（自动装备特别装备、换日 / 掉线后走回迷宫）→ 性能选项（性能档位、判断时间、换算两行、普通战斗不换队、四个后台提前算）→ 凹分选项（选遗物只选高星、四个重开）
  const basic = m.specs.filter(s => s.kind === 'bool' && s.group === 'basic');
  const perf = m.specs.filter(s => s.group === 'perf' && s.kind !== 'bool');
  const perfBox = m.specs.filter(s => s.group === 'perf' && s.kind === 'bool');
  const score = m.specs.filter(s => s.kind === 'bool' && (s.group === 'pick' || s.group === 'reroll'));
  // 三类各自能收起（02:29 用户要的）：默认展开；重画时保持各自上一次的开 / 关
  const was = {};
  hero.querySelectorAll('details.ogroup').forEach(d => { was[d.dataset.g] = d.open; });
  const group = (key, title, body) => '<details class="ogroup" data-g="' + key + '"' + (was[key] === false ? '' : ' open') + '>' +
    '<summary class="ohead">' + esc(title) + '</summary>' + body + '</details>';
  hero.innerHTML = '<h2>' + esc(m.title) + '</h2>' +
    '<div class="queue" id="queue"></div>' +
    '<div class="optrow">' + checkHtml(spec('spend'), 'spend') + '</div>' +
    '<div class="optrow">' + numberHtml(spec('settle')) + '</div>' +
    '<details class="adv"' + (old && old.open ? ' open' : '') + '><summary>更多选项</summary>' +
    group('basic', '基础选项', '<div class="optrow">' + basic.map(s => checkHtml(s)).join('') + '</div>') +
    group('perf', '性能选项', '<div class="optrow perf">' + perf.map(s => s.kind === 'choice' ? choiceHtml(s, ' onchange="perfNote()"') : numberHtml(s, ' oninput="perfNote()"')).join('') + '</div>' +
      '<div class="note perfnote" id="perfnote"></div>' +
      '<div class="optrow">' + perfBox.map(s => checkHtml(s)).join('') + '</div>') +
    group('score', '凹分选项', '<div class="optrow">' + score.map(s => checkHtml(s)).join('') + '</div>') + '</details>' +
    '<div class="gorow"><button class="primary" data-key="maze" onclick="runMaze(false)"' + (m.ready ? '' : ' disabled') + '>开始</button>' +
    '<button class="ghost" data-key="maze" title="' + esc(spec('resume').note || spec('resume').label) + '" onclick="runMaze(true)"' + (m.ready ? '' : ' disabled') + '>接着打</button></div>';
  hero.style.display = '';
  hero.addEventListener('change', savePrefsSoon);
  hero.addEventListener('input', savePrefsSoon);
  const eq = $('o_equip');
  if (eq) eq.addEventListener('change', equipChanged);
  const re = $('o_recover');
  if (re) re.addEventListener('change', recoverChanged);
  perfNote();
  drawQueue();
}
function mazeOpts(resume){
  const o = {queue: queue.map(r => [r[0], r[1]]), resume: !!resume};
  for (const s of menu.maze.specs){
    const el = $('o_' + s.key);
    if (!el) continue;
    o[s.key] = s.kind === 'bool' ? el.checked : s.kind === 'choice' ? el.value : Number(el.value);
  }
  return o;
}
async function runMaze(resume){
  const who = await chooseAccount();
  if (who === null) return;
  const o = mazeOpts(resume), laps = o.queue.reduce((a, r) => a + r[1], 0);
  if (!menu.flags.join_anim){
    if (!await askBox('第一次开始之前：\n\n请先在游戏的设定里，把黎明界迷宫里「角色加入」的动画（演出）关掉。开着的话每次有角色加入都要多等几秒，工具也更容易认错画面。\n\n关好了点「确定」，以后不再提醒。')) return;
    await api('/api/flag', {name: 'join_anim'});
    menu.flags.join_anim = true;
  }
  const noLine = o.resume && o.spend && o.settle > 0;   // 接手的那一局不看分数线（2026-12-09 用户定：照旧不估分、直接打，开始时弹窗说清楚）
  if (o.spend && !await askBox('注意：这一次会真实使用门票。\n\n勾了「使用门票」：每成功打完一局（打掉最终首领、结算）用 1 张门票，排队表一共 ' + laps + ' 局，最多用 ' + laps + ' 张。' +
      (o.settle > 0 ? '\n估分没到 ' + o.settle + ' 的局会撤退重打，不用门票、不算一局' + (o.resume ? '（「接着打」接手的那一局除外，见下一个提示）' : '') + '。' : '') + '\n确定开始吗？')) return;
  if (noLine && !await askBox('注意：接手的那一局不看「到多少分才结算」（' + o.settle + ' 分）。\n\n' +
      '点了「接着打」：游戏里如果有一局打到一半，工具从那一局接手往下打。接手以前打了几场普通战、几场极难看不到，所以这一局不估分，' +
      '走到最终首领跟前直接打、结算——分数不到 ' + o.settle + ' 也会结算，用掉 1 张门票。\n' +
      '之后新开的局照常：估分不到 ' + o.settle + ' 就撤退重打。\n\n确定开始吗？')) return;
  if (o.resume && !await askBox('接着打进行中的一局。\n\n游戏里如果有一局打到一半，工具会从那一局的地图接手往下打；该撤退重开的时候（某一场打了几次都没过、勾了的重开选项不满足）会把那一局撤退掉。' +
      (noLine ? '' : '\n中途接手的局不估分（接手以前打了几场看不到）' + (o.spend ? '，走到最终首领跟前也不按分数线撤退，直接打。' : '。')) +
      (o.spend ? '' : '\n没勾「使用门票」：走到最终首领跟前就停下，不打它。') + '\n确定开始吗？')) return;
  const r = await api('/api/run', {key: 'maze', opts: o, account: who});
  if (!r.ok && r.msg) await tellBox(r.msg);
  loadAccounts();
  poll();
}

// ---- 首次设置：没做过的时候最上面出这一栏（模拟程序准备好了才点得了：扫描要用它的国服数据）----
let firstRun = false;
function drawFirst(){
  const el = $('first');
  if (!firstRun){ el.style.display = 'none'; el.innerHTML = ''; return; }
  el.innerHTML = '<h2>首次设置 <small>只在第一次用的时候做一遍</small></h2>' +
    '<div class="note">看运行环境、MuMu、挂机要用的几样行不行（不点游戏，约一分钟），提醒你改游戏里的一项设置，最后扫描一次角色和练度。先把 MuMu 和游戏开起来。</div>' +
    '<div class="gorow"><button class="primary" data-key="first_run" onclick="run(\'first_run\')">开始首次设置</button>' +
    '<button class="ghost" onclick="skipFirst()">不用了</button></div>';
  el.style.display = '';
  setButtons();
}
async function skipFirst(){
  if (!await askBox('不做首次设置了吗？\n\n以后这一栏不再出现。要扫描角色和练度，在「扫描角色和练度」那一栏点「完整扫描」。')) return;
  const r = await api('/api/first_skip', {});
  if (!r.ok && r.msg){ await tellBox(r.msg); return; }
  firstRun = false; drawFirst();
}
// ---- 第一次勾「编完队自动装备特别装备」：说清楚工具要去游戏设定里改什么，同意才留着这个勾（2026-12-02 用户定）----
async function equipChanged(e){
  const box = e.target;
  if (!box.checked || (menu.flags || {}).ex_ok) return;
  const ok = await askBox('勾了「编完队自动装备特别装备」：工具编好队以后用游戏里的一键装备给这队装特别装备（EX 装备）。\n\n' +
    '开打之前，工具会先去游戏的「设定 → 角色」看「特别装备一键装备时的排除设定」。它开着的话，一键装备不会拿 3 队战斗里其他角色、' +
    '竞技场防卫角色、支援角色已经装着的特别装备，所以工具会把它改成「关闭」——这样那些角色身上的特别装备也可能被换走。\n\n' +
    '「自动特别装备设定」照你在游戏里选好的来：四个优先属性值按什么排、勾不勾「选择其他角色装备中的特别装备」都跟着你，工具只点「确认」。\n\n' +
    '同意工具去改这一项吗？不同意的话，这个勾会取消。');
  if (ok){ await api('/api/flag', {name: 'ex_ok'}); menu.flags.ex_ok = true; }
  else { box.checked = false; savePrefsSoon(); }      // 弹窗开着的时候已经把「勾着」记下了，要再记一次
}

// ---- 勾「换日 / 掉线后自己走回迷宫」：说清楚每日奖励这些画面都会跳过（2027-01-02 用户要的；每次勾上都说，不同意就去掉这个勾）----
async function recoverChanged(e){
  const box = e.target;
  if (!box.checked) return;
  const ok = await askBox('勾了「换日 / 掉线后自己走回迷宫」：每天 5 点换日、或者掉线以后，工具自己从标题画面走回迷宫，接着打。\n\n' +
    '路上的每日奖励这些画面都会直接跳过：登录奖励、新年抽签、公告、生日剧情的提示。跳过的是演出，奖励照常由游戏发。\n\n' +
    '要自己点进去领的（每日任务、礼物盒、每日免费扭蛋这些）工具不会领，记得自己去领。\n\n' +
    '不想跳过就点「取消」，这个勾会去掉：换日、掉线时工具停下，等你自己来。');
  if (!ok){ box.checked = false; savePrefsSoon(); }
}

// ---- 「扫描角色和练度」那一栏（2026-12-06 用户定：单独一栏，放在「统计」上面；标题后面不写当前练度）----
// 上面一行选练度（多账号一个账号一份，名字自己起）、新建、改名、删除；下面是完整扫描、继续扫描、各项单独扫。扫描都写进选中的那个练度
let acc = null;
function curAcc(){ return acc ? (acc.list.find(x => x.current) || acc.list[0]) : null; }
function shortTime(t){ const m = String(t || '').match(/^\d{4}-(\d{2}-\d{2}) (\d{2}:\d{2})/); return m ? m[1] + ' ' + m[2] : String(t || ''); }
function scanBtn(key){ const it = (menu.scan || []).find(x => x.key === key); return it ? btnHtml(it) : ''; }
function drawScan(){
  if (!acc || !menu) return;
  const cur = curAcc() || {name: '', units: 0, updated: ''}, p = acc.progress;
  $('scanbody').innerHTML =
    '<div class="acrow"><span>练度</span><select id="acsel" data-lock="1" onchange="acSelect(this.value)" title="扫描写进哪个练度；有好几个游戏账号的一个账号建一个">' +
    acc.list.map(x => '<option value="' + esc(x.file) + '"' + (x.current ? ' selected' : '') + '>' + esc(x.name) + '</option>').join('') + '</select>' +
    '<button class="mini" data-lock="1" onclick="acNew()" title="再建一个练度（另一个游戏账号用）">新建</button>' +
    '<button class="mini" data-lock="1" onclick="acRename()">改名</button>' +
    '<button class="mini" data-lock="many" onclick="acDelete()" title="删掉这个练度和它的账号数据">删除</button></div>' +
    '<div class="note acinfo">' + esc(cur.units ? cur.units + ' 个角色，' + shortTime(cur.updated) + ' 扫描的' : '还没扫过：先点「完整扫描」') + '</div>' +
    '<div class="btns">' + scanBtn('scan') + scanBtn('scan_continue') + '</div>' +
    (p ? '<div class="note warn">' + esc('上一次（' + p.when + '）' + p.text + '——点「继续扫描」接着扫') + '</div>' : '') +
    '<div class="note">单独扫一项（别的不动）：</div><div class="btns">' + ['scan_units', 'scan_one', 'scan_knight', 'scan_ex5', 'scan_alpha'].map(scanBtn).join('') + '</div>';
  setButtons();
}
async function loadAccounts(){ try { acc = await api('/api/accounts'); drawScan(); } catch (e) {} }
async function acOp(body){
  const r = await api('/api/accounts', body);
  if (r.accounts){ acc = r.accounts; drawScan(); }
  if (!r.ok && r.msg) await tellBox(r.msg);
  return !!r.ok;
}
function acSelect(file){ return acOp({op: 'select', file: file}); }
async function acNew(){
  const name = await promptBox('新建一个练度（有好几个游戏账号的，一个账号建一个）。新建的是空的：选着它点「完整扫描」，扫描就写进它。\n\n起个名字：', acc.suggest, acc.name_max);
  if (name === null) return;
  await acOp({op: 'new', name: name});
}
async function acRename(){
  const cur = curAcc();
  const name = await promptBox('给练度「' + cur.name + '」改个名字：', cur.name, acc.name_max);
  if (name === null || name === cur.name) return;
  await acOp({op: 'rename', file: cur.file, name: name});
}
async function acDelete(){
  const cur = curAcc();
  if (!await askBox('删掉练度「' + cur.name + '」吗？\n\n它的账号数据（' + (cur.units ? cur.units + ' 个角色' : '还没扫过') + '）和没扫完的进度会一起删掉，删了就找不回来。')) return;
  await acOp({op: 'delete', file: cur.file});
}
// 点「黎明界迷宫」开始时：有两个以上练度就问这一次用哪个（只有一个不问）。返回选的那个的文件名（一个练度时是空的）；取消返回 null
async function chooseAccount(){
  await loadAccounts();
  if (!acc || acc.list.length < 2) return '';
  const i = await listBox('这一次用哪个练度？\n游戏里现在登的是哪个账号，就选哪个。',
    acc.list.map(x => x.name + '（' + (x.units ? x.units + ' 个角色' : '还没扫过') + '）'), Math.max(0, acc.list.findIndex(x => x.current)));
  return i < 0 ? null : acc.list[i].file;
}
// 单个角色练度（2027-01-02 用户要的）：每次国服更新以后第一次点才弹窗——游戏停在哪、要不要把这个角色的品级和装备用于所有角色；
// 之后再点直接扫、只更新停着的这一个，到下一次国服更新再问一次。问过没有由后台记（扫成了才算问过，见 gui.py 的 one_ask）。
// 返回要跑哪一项；取消、或者还没有账号数据返回空的
async function oneKey(){
  await loadAccounts();
  const cur = curAcc();
  if (!cur || !cur.units){
    await tellBox('还没有账号数据，没地方更新。\n\n先点一次「完整扫描」，以后哪个角色练了、或者刚抽到新角色，再用「单个角色练度」只扫那一个。');
    return '';
  }
  if (!acc.one_ask) return 'scan_one';
  const i = await pickBox('请先在模拟器里点「角色」，点进要扫描的那个角色，停在右边有「装备」「才能开花」这些页签的页面。\n\n' +
    '要把这个角色的品级和装备用于所有角色吗？\n' +
    '· 只更新它：别的角色不动。\n' +
    '· 用于所有角色：' + (acc.list.length > 1 ? '练度「' + cur.name + '」' : '账号') + '里 ' + cur.units +
    ' 个角色的品级和六格装备都改成和它一样，等级、星级、专武、技能不变。适合国服更新以后、所有角色都升好了新品级的时候用。\n\n' +
    '每次国服更新只问这一次，之后再点就直接扫、只更新停着的那个角色。', ['只更新它', '用于所有角色'], 0);
  return i < 0 ? '' : i === 0 ? 'scan_one' : 'scan_one_all';
}
function noProgress(key){
  return key === 'scan_continue' && !(acc && acc.progress) ? '没有扫到一半停下的：上一次扫完了，或者停下超过 24 小时了' : '';
}

// ---- 「其他」和「测试」两栏 ----
function btnHtml(it){
  return '<button data-key="' + esc(it.key) + '" title="' + esc(it.desc || '') + '" onclick="run(\'' + esc(it.key) + '\')">' + esc(it.title) + '</button>';
}
function drawLists(){
  $('grid').innerHTML = menu.other.map(btnHtml).join('');
  $('simcard').style.display = menu.devmode ? '' : 'none';     // 「模拟和账号」只在开发版有
  $('tests').style.display = menu.test.length ? '' : 'none';
  const c = menu.dev && menu.dev.claude;
  $('testgrid').innerHTML = menu.test.map(btnHtml).join('') + (c ?
    '<div class="devrow"><label title="认不出的画面等过时限以后，先把截图发给 Claude 看一眼，在规矩以内选下一步。只在开发时有。">' +
    '<input type="checkbox" id="claude_on"' + (c.on ? ' checked' : '') + ' onchange="claudeSet(this.checked)"> 认不出的画面问 Claude</label>' +
    (c.key ? '<span class="note">API 密钥已经有了</span>' :
      '<span class="keyrow"><input type="password" id="claude_key" placeholder="还没有 API 密钥：贴在这里" autocomplete="off"><button onclick="claudeKey()">存</button></span>') + '</div>' : '');
}
async function claudeSet(on){ await api('/api/flag', {name: 'claude_help', value: !!on}); menu.dev.claude.on = !!on; }
async function claudeKey(){
  const v = $('claude_key').value.trim();
  if (!v) return;
  const r = await api('/api/key', {key: v});
  if (!r.ok){ await tellBox(r.msg || '没存上'); return; }
  menu.dev.claude.key = true; drawLists(); setButtons();
}
function find(key){ return [].concat(menu.scan || [], menu.other || [], menu.test || []).find(it => it.key === key); }
// 卸载：先列出要删哪几处、多大，点「卸载」才删；成了以后后台退出、这个窗口关掉，删完由后台弹窗口说结果（tools/uninstall.py）
async function uninstallAsk(){
  tellBox('正在看要删哪些……');
  let r;
  try { r = await api('/api/uninstall'); } catch (e) { r = {ok: false, why: '后台没有回答，再点一次。'}; }
  if (!r.ok){ await tellBox(r.why); return; }
  if (await pickBox(r.text, ['卸载'], -1, true) < 0) return;
  const got = await api('/api/uninstall', {});
  if (!got.ok){ await tellBox(got.msg || '没能开始卸载'); return; }
  gone = true;
  document.body.innerHTML = '<div style="padding:28px;font-size:14px">正在卸载，删完会弹一个窗口告诉你。这个窗口可以关了。</div>';
  setTimeout(() => { try { window.close(); } catch (e) {} }, 400);
}
async function run(key){
  if (key === 'uninstall') return uninstallAsk();
  if (key === 'scan_one' && !(key = await oneKey())) return;
  const it = find(key);
  if (it && it.confirm && !await askBox(it.confirm)) return;
  const p = acc && acc.progress;
  if ((key === 'scan' || key === 'scan_units') && p && !await askBox('上一次扫到一半停下了（' + p.when + '：' + p.text + '）。\n\n' +
      (key === 'scan' ? '「完整扫描」' : '「角色练度」') + '会从头扫，上一次的进度就不要了；要接着上一次扫，点「继续扫描」。\n\n确定从头扫吗？')) return;
  const r = await api('/api/run', {key});
  if (!r.ok && r.msg) await tellBox(r.msg);
  detail(true);
  poll();
}
function setButtons(){
  for (const b of document.querySelectorAll('button[data-key]')){
    if (b.dataset.t === undefined) b.dataset.t = b.title || '';
    const why = simWhy(b.dataset.key) || noProgress(b.dataset.key);
    b.disabled = running || (b.dataset.key === 'maze' && !menu.maze.ready) || !!why;
    b.title = why || b.dataset.t;
  }
  for (const el of document.querySelectorAll('[data-lock]'))          // 练度那一行：有功能在跑时不能改（它正用着某一个练度）
    el.disabled = running || (el.dataset.lock === 'many' && !(acc && acc.list.length > 1));
}
// 模拟程序还没好（没下载、在下载、在准备、在热身）时功能都不能点；没接上时只有不用模拟程序的几项（导出排查包、恢复初始状态）能点；
// 导出排查包什么时候都能点（anytime）
function featItem(key){ return [].concat(menu.scan || [], menu.other || [], menu.test || []).find(x => x.key === key); }
function featNeedsSim(key){
  if (key === 'maze') return true;
  const it = featItem(key);
  return !it || it.sim !== false;
}
function simWhy(key){
  const b = simBrief;
  if (!b || !b.blocked) return '';
  const it = featItem(key);
  if (it && it.anytime) return '';
  if (!featNeedsSim(key) && b.state === '没接模拟' && !b.missing && !b.job) return '';
  return b.blocked;
}
function firstLine(t){ return String(t || '').split('\n')[0]; }      // 原因的第一行是给人看的，后面几行是它自己的日志（悬停能看到全部）
function simStatus(b){            // 没有在跑的功能、模拟程序又没好的时候，最上面那一栏写什么
  if (!b || !b.blocked) return null;
  if (b.job === 'sync') return {cls: 'run', what: '正在换新版', doing: 'PCRCalculator 的新版：启动、试算一场，没问题才换过去，弄完才能操作。不想等就点下面「模拟」那一行'};
  if (b.job === 'download' || b.job === 'import') return {cls: 'run', what: b.job === 'import' ? '正在导入模拟程序' : '正在下载模拟程序', doing: b.text + '，弄完才能操作'};
  if (b.missing) return {cls: 'ask', what: '还没有模拟程序',
                         doing: (b.reason && b.reason !== '还没有 PCRCalculator 的模拟程序' ? b.reason + '。' : '') + '先下载 PCRCalculator 的模拟程序才能用——点下面「模拟」那一行'};
  if (b.job === 'start' || b.state === '模拟正在准备')
    return {cls: 'run', what: '模拟正在准备', doing: 'PCRCalculator 在加载数据（' + (b.waited || 0) + ' 秒），好了以后热身，热完才能操作'};
  if (b.job === 'warm'){
    const w = b.warm || [0, 0];
    return {cls: 'run', what: '正在热身', doing: '模拟程序在读角色和关卡的资源' + (w[1] ? '（' + w[0] + '/' + w[1] + ' 场）' : '') + '，热完才能操作' + (b.trial ? '。这是 PCRCalculator 的新版第一次热身，不想等就点下面「模拟」那一行' : '')};
  }
  return {cls: 'bad', what: '没接模拟', doing: (firstLine(b.reason) || '模拟程序没接上') + '——点下面「模拟」那一行重新启动'};
}
function detail(set){
  const on = set === undefined ? !document.body.classList.contains('detail') : set;
  document.body.classList.toggle('detail', on);
  $('bdetail').textContent = on ? '◂ 返回' : '输出 ▸';
  try { localStorage.setItem('xlnpcr_detail', on ? '1' : '0'); } catch (e) {}
  if (on){ const log = $('log'); log.scrollTop = log.scrollHeight; }
}

// ---- 脚本问问题的时候：把问的那一行拆成「问的话」和「能选的答案」 ----
async function send(){ const v = $('inp').value; $('inp').value = ''; lastQ = ''; const r = await api('/api/input', {text: v}); if (!r.ok && r.msg) await tellBox(r.msg); }
function quick(c){ $('inp').value = c; send(); }
function askParts(q){
  let text = String(q || '').trim().replace(/[>＞:：]\s*$/, '').trim();
  const out = {text: text, choices: [], free: true};
  const parts = text.split(/[；;]/).map(x => x.trim()).filter(x => x);
  const kv = parts.map(p => p.match(/^(直接回车|回车|[A-Za-z0-9]{1,3})\s*=\s*(.+)$/));
  if (kv.length >= 2 && kv.every(m => m)){
    out.text = '这一步怎么办？'; out.free = false;
    for (const m of kv) out.choices.push([m[1].indexOf('回车') >= 0 ? '' : m[1], m[2]]);
    return out;
  }
  const yn = text.match(/\s*\[(Y\/n|y\/N)\]$/);
  if (yn){
    out.text = text.slice(0, yn.index).trim(); out.free = false;
    const yes = ['y', '是'], no = ['n', '否'];
    out.choices = yn[1] === 'Y/n' ? [yes, no] : [no, yes];
    return out;
  }
  if (/然后回车/.test(text)){ out.choices.push(['', '我弄好了']); out.free = false; out.text = text.replace(/[，,]?\s*然后回车/, ''); }
  return out;
}
function drawAsk(s){
  const on = !!(s.running && s.asking);
  $('ask').className = on ? 'on' : '';
  if (!on){ lastQ = ''; return; }
  const q = (s.tail || '').trim();
  if (q === lastQ) return;
  lastQ = q;
  const a = askParts(q);
  $('askq').textContent = a.text;
  $('askbtns').innerHTML = a.choices.map(([v, lb], i) => '<button' + (i === 0 ? ' class="pri"' : '') + ' onclick="quick(\'' + v + '\')">' + esc(lb) + '</button>').join(' ');
  $('inp').style.display = $('asksend').style.display = a.free ? '' : 'none';
  if (a.free) $('inp').focus();
}
async function stop(force){ if (force && !await askBox('强制结束会立刻掐掉这一项。如果它正在点游戏，手指可能还按着，回游戏里看一眼。确定吗？')) return; await api('/api/stop', {force: !!force}); }

// ---- 状态下面那排小标签（脚本报上来的进度）----
function fmt(s){ const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ' 小时 ' : '') + (m ? m + ' 分 ' : '') + (s % 60) + ' 秒'; }
function drawChips(f){
  const c = [];
  if (f.guild) c.push('<span class="chip gold"><b>' + esc(f.guild) + '</b></span>');
  if (f.train) c.push('<span class="chip">训练 <b>' + esc(f.train) + '</b> 关</span>');
  if (f.lap) c.push('<span class="chip">第 <b>' + esc(f.lap) + '</b>' + (f.laps ? ' / ' + esc(f.laps) : '') + ' 局</span>');
  if (f.score) c.push('<span class="chip gold">打掉最终首领能得 <b>' + esc(f.score) + '</b> 分</span>');      // 一行放不下时后面的截掉：分数排在前面
  if (f.area) c.push('<span class="chip">区域 <b>' + esc(f.area) + '</b></span>');
  if (f.wins || f.losses) c.push('<span class="chip">战斗 赢 <b>' + (f.wins || 0) + '</b> · 输 <b>' + (f.losses || 0) + '</b></span>');
  if (f.restarts) c.push('<span class="chip">重开 <b>' + esc(f.restarts) + '</b> 次</span>');
  if (f.recovers) c.push('<span class="chip">走回迷宫 <b>' + esc(f.recovers) + '</b> 次</span>');
  if (f.hand) c.push('<span class="chip gold"><b>有个画面认不出来：请到模拟器里手动点过去</b></span>');
  $('chips').innerHTML = c.join(''); $('chips').className = c.length ? 'on' : '';
}
// 跑起来以后小标签和「模拟」那一行用同一个位置（2026-12-27）：模拟程序那边要你注意的时候照旧显示「模拟」那一行
function chipRow(){
  const b = simBrief || {}, chips = $('chips');
  const simNeeds = !b.state || b.state !== '在' || !!b.job || !!b.low || !!b.newer || !!b.missing;
  const on = running && chips.className === 'on' && !simNeeds;
  document.body.classList.toggle('chiprow', on);
  chips.title = on ? [...chips.querySelectorAll('.chip')].map(x => x.textContent).join('　') + '\n' + $('simtxt').textContent : '';
  const right = chips.getBoundingClientRect().right;                 // 一行放不下、只露出半截的小标签不显示（悬停能看到全部）
  for (const x of chips.querySelectorAll('.chip')) x.style.visibility = on && x.getBoundingClientRect().right > right + 0.5 ? 'hidden' : '';
}

// ---- 统计 ----
function tbl(head, rows){
  return '<table class="st"><tr>' + head.map(h => '<th>' + esc(h) + '</th>').join('') + '</tr>' +
    rows.map(r => '<tr>' + r.map(c => '<td>' + esc(c === null || c === undefined ? '—' : c) + '</td>').join('') + '</tr>').join('') + '</table>';
}
let runsOpen = true;                 // 「运行记录」那一块开着没有（重画的时候照旧）
async function loadStats(){          // 统计：各公会的成绩、运行记录（照 V1.14：每跑一次一条，新的在前；整块能收起，每一条也能点开 / 收起。2026-12-04 16:14 用户定）
                                     // 表头「结算局数」：只算结算了的局，标题不加括号（2026-12-11 用户定）
  try {
    const s = await api('/api/stats');
    const g = (s.guilds || []).filter(r => r.scored), runs = s.runs || [];
    let h = '';
    if (g.length) h += '<h4>各公会的成绩</h4>' + tbl(['公会', '结算局数', '平均', '最高', '一局约几分钟'], g.map(r => [r.guild, r.scored, r.avg, r.best, r.minutes]));
    if (runs.length) h += '<details class="runs"' + (runsOpen ? ' open' : '') + ' ontoggle="runsOpen = this.open"><summary>运行记录</summary><div class="runlist">' +
      runs.map((r, i) => '<details' + (i === 0 ? ' open' : '') + '><summary>' + esc(r.when) + '　' + esc(r.title) + (r.head ? '　' + esc(r.head) : '') +
        '</summary><pre>' + esc(r.text) + '</pre></details>').join('') + '</div></details>';
    $('statsbody').innerHTML = h || '<div>还没有数据：跑完一次这里就有运行记录；结算过一局，这里就有各公会的成绩（撤退的局不算）。</div>';
  } catch (e) {}
}

// ---- 模拟：状态下面那一行（两个版本都有）和「模拟和账号」那一栏（只在开发版有） ----
// 正式版没有那一栏：首次设置的下载、换到新版（换到一半先不换）、没接上时重启，都是点「模拟」那一行；开发版点那一行打开那一栏。
let simInfo = null, simBrief = null;
function simAction(b){
  if (menu && menu.devmode) return 'open';
  if (b && (b.job === 'sync' || (b.job === 'warm' && b.trial))) return 'cancel';      // 正在换新版，或者换上了、第一次热身还没做完
  if (!b || b.job) return '';
  if (b.missing) return 'download';
  if (b.newer && !b.getting) return 'sync';
  if (b.state === '没接模拟') return 'restart';
  return '';
}
// PCRCalculator 有新版的时候说的那半句（2027-01-02：后台下载、下好再换，原来的照常用）。那一行很窄，只放短的；为什么先不换写在悬停说明和弹窗里
function simNew(b, act){
  if (!b.newer || b.missing || b.job === 'sync') return '';
  const v = b.latest;
  if (b.getting) return '新版 ' + v + ' 正在后台下载' + (b.getting[1] ? ' ' + b.getting[0] + '/' + b.getting[1] + ' MB' : '');
  if (b.auto === 'ready') return '新版 ' + v + ' 下好了，下次打开时换';
  if (b.hold) return '有新版 ' + v + '，这次先不换';
  return '有新版 ' + v + (b.auto === 'on' ? '，等一下自动换' : act === 'sync' ? '，点这里换' : '');
}
function drawSimLine(b){
  if (!b) return;
  simBrief = b;
  const act = simAction(b), dev = !!(menu && menu.devmode);
  const cls = b.job ? 'wait' : b.state === '在' ? 'ok' : b.state === '模拟正在准备' ? 'wait' : 'bad';     // 热身、下载时也是黄的：还没好
  $('simline').className = cls + (act ? ' act' : '');
  let t;
  if (b.missing && !b.job) t = '没接模拟：还没有 PCRCalculator 的模拟程序——' + (dev ? '在「模拟和账号」里下载' : '点这里下载或本地导入');
  else if (b.state === '没接模拟' && !b.job) t = '没接模拟：' + (firstLine(b.reason) || b.text) + (act === 'restart' ? '——点这里重新启动' : '');
  else t = '模拟：' + b.text;
  const full = t, news = simNew(b, act);
  if (act === 'cancel') t = '模拟：' + (b.job === 'warm' ? '新版热身 ' + b.warm[0] + '/' + b.warm[1] + ' 场' : b.text) + '——点这里先不换';
  if (news) t = (/，热身好了$/.test(t) ? '模拟：在' : t) + '（' + news + '）';
  if (b.low) t += '（' + b.low + '）';          // 缓存所在的盘快满了（2026-12-27）：详细的在悬停说明里
  $('simtxt').textContent = t;
  const si = (menu && menu.sim) || {};
  $('simline').title = (b.job === 'warm' && b.trial ? full + '\n' : '') + (news ? full + '\n' + news + (b.hold && !b.getting ? '：' + b.hold : '') + (act === 'sync' && b.auto !== 'ask' ? '。点一下可以现在换' : '') + '\n' : '') +
    (b.reason ? b.reason + '\n' : '') + (b.disk ? b.disk + '\n' : '') + '战斗模拟由 PCRCalculator 提供' +
    (si.source ? '（' + si.source + '，许可证 ' + si.license_name + '）' : '') + '。新龙娘pcr 只通过它的接口调用，不改它的程序。';
  $('cn').textContent = b.cn ? '当前版本：国服 ' + b.cn : '';
  $('simsum').textContent = b.newer ? '有新版' : '';
}
// ---- 一打开就要处理的几件事，一件一件来（这一次打开里问过的不再问）：
// ① 新龙娘pcr 有新版本 → ② 还没有模拟程序（首次下载）→ ③ PCRCalculator 有新版本。每次打开界面都查（2026-12-02 用户定），没有手动「检查更新」。
// 有新版本就自动更新（2026-12-05 用户定）：① 和 ③ 由后台自己换，这里只把输出打开给你看；后台说要问的（设置里关了自动更新、
// PCRCalculator 新版的许可证变了、用的是你自己装的那一份）才弹窗。② 首次下载要你看过许可证、自己点同意，照旧弹窗。
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(ok, sec){ const end = Date.now() + sec * 1000; while (Date.now() < end){ if (ok()) return true; await sleep(400); } return ok(); }
let popped = false;
async function startupPopups(){
  if (popped) return;
  popped = true;
  let u = null;
  for (let i = 0; i < 25; i++){
    try { u = await api('/api/update_info'); } catch (e) { u = null; break; }
    if (u.state !== 'pending') break;
    await sleep(1000);
  }
  if (u && u.state === 'new' && u.auto){ detail(true); return; }      // 后台在自动更新：看着输出，换好了界面自己重新打开
  if (u && u.state === 'new'){
    await until(() => $('dlg').hidden, 600);
    if (await askBox('新龙娘pcr 有新版本 ' + u.show + '（现在是 ' + u.have + '）。\n\n现在更新吗？只换程序本身，你的设置、账号数据、运行记录都不动，换下来的旧文件留一份。' +
        '更新好了界面会自己重新打开。')){
      const r = await api('/api/run', {key: 'update'});
      if (r.ok){ detail(true); return; }            // 在更新：看着输出，别的等重新打开以后再问
      if (r.msg) await tellBox(r.msg);
    }
  }
  await until(() => simBrief && (simBrief.missing || simBrief.job || simBrief.state !== '没接模拟'), 15);
  if (simBrief && simBrief.missing && !simBrief.job){
    await until(() => $('dlg').hidden, 600);
    await simDownload(false);
    return;
  }
  await until(() => simBrief && simBrief.checked && simBrief.auto !== 'pending', 120);
  if (simBrief && simBrief.newer && simBrief.auto === 'ask' && !simBrief.missing && !(simBrief.job === 'download' || simBrief.job === 'sync' || simBrief.job === 'import')){
    await until(() => $('dlg').hidden, 600);
    await simDownload(true);
  }
}
async function restartNow(){         // 新龙娘pcr 换上了新版本：这个窗口关掉，后台会重新打开一个新的
  if (gone) return;
  gone = true;
  try { await api('/api/restart', {}); } catch (e) {}
  document.body.innerHTML = '<div style="padding:28px;font-size:14px">更新好了，新的界面窗口马上打开；这个窗口可以关了。</div>';
  setTimeout(() => { try { window.close(); } catch (e) {} }, 400);
}
async function simClick(){
  const b = simBrief, act = simAction(b);
  if (act === 'open') openSim();
  else if (act === 'download') simDownload(false);
  else if (act === 'sync') simSync();
  else if (act === 'cancel' && await askBox((b.job === 'warm' ? 'PCRCalculator 的新版换上了，正在第一次热身：要补下一些战斗资源，网速慢的话会久一点。热完就能用，热到一半出了问题会自动退回原来的那一版。'
      : '正在换上 PCRCalculator 的新版：要启动它（第一次要下游戏数据，一般几分钟）、试算一场，没问题才换过去。') +
      '\n\n先不换，接着用原来的那一版吗？以后想换，点「模拟」那一行。')) api('/api/sim/cancel_sync', {});
  else if (act === 'restart' && await askBox('模拟程序没接上：' + (firstLine(b.reason) || b.text) + '\n\n重新启动它吗？（要等它加载、热身，一般一两分钟）')) simRestart();
}
function simRefresh(){ if (menu && menu.devmode && $('simcard').open) loadSim(); }
function openSim(){ const c = $('simcard'); c.open = true; loadSim(); c.scrollIntoView({block: 'nearest'}); }
async function loadSim(){
  try { simInfo = await api('/api/sim'); } catch (e) { return; }
  const i = simInfo, u = i.update || {}, a = i.account;
  const mem = i.memory_mb ? '　内存 ' + (i.memory_mb / 1024).toFixed(1) + ' GB' : '';
  const rows = [];
  rows.push('<div><b>' + esc(i.text) + '</b>' + mem + '</div>');
  if (i.reason && i.state === '没接模拟') rows.push('<div class="warn">' + esc(i.reason) + '</div>');
  rows.push('<div>模拟程序：' + (i.folder ? esc(i.folder) + (i.version ? '（' + esc(i.version) + '）' : '') + (i.own ? '　你自己装的' : '　下载的') : '还没有') + '</div>');
  if (i.cn) rows.push('<div>国服数据：' + esc(i.cn) + '</div>');
  if (i.job === 'sync' || (i.job === 'warm' && i.trial)) rows.push('<div class="warn">正在换上新版 <button onclick="api(\'/api/sim/cancel_sync\', {})">先不换</button></div>');
  else if (u.newer) rows.push('<div class="warn">有新版 ' + esc(u.latest) + '（你现在是 ' + esc(u.have || '？') + '）' +
    (i.getting ? '正在后台下载 ' + i.getting[0] + '/' + i.getting[1] + ' MB' : (i.hold ? '先不换：' + esc(i.hold) + '。' : '') + '<button onclick="simSync()">同步</button>') + '</div>');
  else if (u.error) rows.push('<div>新版：' + esc(u.error) + '</div>');
  else if (u.latest) rows.push('<div>新版：没有（GitHub 上最新是 ' + esc(u.latest) + '，' + esc(u.checked || '') + ' 查的）</div>');
  if (!i.folder || (!i.installed && !i.own)) rows.push('<div><button class="primary" onclick="simDownload()">下载 PCRCalculator 的模拟程序</button> <button onclick="simImport()">本地导入</button></div>');
  rows.push('<div class="keyrow"><input id="simfolder" placeholder="或者填你自己装好的 PCRCalculator 文件夹" value="' + esc(i.own ? i.folder : '') + '"><button onclick="simFolder()">用这个</button></div>');
  rows.push('<div><button onclick="simRestart()">重新启动模拟程序</button></div>');
  rows.push('<div>它自己下载的游戏数据和资源放在：' + esc(i.cache_dir) + '</div>');
  if (i.error) rows.push('<div class="warn">上一次出错：' + esc(i.error) + '</div>');
  rows.push('<h4>账号数据</h4>');
  rows.push(a ? '<div>' + a.units + ' 个角色（' + esc(a.source) + '，' + esc(a.updated) + '）；阿尔法强化 ' + a.alpha + ' 个节点（扫描时问的）</div>'
              : '<div class="warn">还没有：在「扫描角色和练度」那一栏点「完整扫描」。</div>');
  rows.push('<div class="fine">战斗模拟由 PCRCalculator 提供（' + esc(i.source) + '，许可证 ' + esc(i.license_name) + '）。新龙娘pcr 只通过它的接口调用，不改它的程序。</div>');
  $('simbody').innerHTML = rows.join('');
}
// 要模拟程序（首次设置、同步到新版）：先选在线下载还是本地导入（2026-12-06 用户要的：连不上 GitHub、手里已经有包的可以本地导入）
async function simDownload(sync){
  const r = await api('/api/sim/release');
  const have = (simBrief && simBrief.have) || '';
  const hold = (sync && simBrief && simBrief.hold) || '';
  const head = sync ? 'PCRCalculator 有新版本' + (r.ok ? ' ' + r.version : '') + (have ? '（现在是 ' + have + '）' : '') + '。\n' +
                      (hold ? '这次没有自动换：' + hold + '。\n' : '') + '\n'
                    : '首次设置：要先装好 PCRCalculator 的模拟程序（战斗都靠它算）。\n\n';
  if (sync && r.ok && r.ready && simBrief && simBrief.auto !== 'ask'){        // 后台已经下好了（许可证没变才会自己下）：问一句就换
    if (!await askBox(head + '新版已经下好了，现在换上吗？\n\n要启动它、试算一场，没问题才换过去，接着热身。一般要几分钟，这段时间不能跑功能；不行就接着用原来的那一版。')) return;
    const y = await api('/api/sim/sync', {});
    if (!y.ok && y.msg) await tellBox(y.msg);
    return;
  }
  const pick = await pickBox(head + (r.ok ? '在线下载：从它在 GitHub 的官方发布页下载 ' + r.asset + '（' + r.size_mb + ' MB' + (r.ready ? '，已经下好了' : '') + '），下一步给你看许可证。'
                                          : '现在连不上它在 GitHub 的发布页（' + (r.msg || '查不到') + '），在线下载用不了。') +
    '\n\n本地导入：连不上 GitHub、或者已经用浏览器下好了它的压缩包，选这个，下一步告诉你怎么做。', r.ok ? ['在线下载', '本地导入'] : ['本地导入']);
  if (pick < 0) return;
  if (!r.ok || pick === 1) return simImport(sync);
  const text = (sync ? '换到新版：' : '首次设置：') + '从 PCRCalculator 的官方发布页下载 ' + r.asset + '（' + r.size_mb + ' MB' + (r.ready ? '，已经下好了' : '') + '）\n' + r.url +
    '\n\n只取出里面的 server 文件夹（模拟程序），原样使用，不改它。下好以后先启动、试算一场，没问题才用' +
    (sync ? '；旧版留着，不行就继续用旧版。' + (r.ready ? '' : '下载的时候原来的照常用。') + '换上的时候要等几分钟，这段时间不能跑功能' : '') + '。' +
    '\n\n源码：' + r.source + '\n许可证：' + r.license_name + '\n' + r.license_url + (r.license ? '\n\n—— 许可证原文 ——\n' + r.license : '') +
    '\n\n同意许可证、' + (r.ready ? '现在换上' : '开始下载') + '吗？';
  if (!await askBox(text)) return;
  const x = await api(sync ? '/api/sim/sync' : '/api/sim/download', {});
  if (!x.ok && x.msg) await tellBox(x.msg);
  simRefresh();
}
// 本地导入：照着三步做——下载包、放进「导入」文件夹、点「开始导入」。打开文件夹以后这个框还在，放好了接着点
async function simImport(sync){
  let d;
  try { d = await api('/api/sim/import_info'); } catch (e) { return; }
  const steps = '本地导入 PCRCalculator 的模拟程序，照这三步做：\n\n' +
    '① 下载压缩包：用浏览器打开\n' + d.page + '\n在最新版（标着 Latest）下面的 Assets 里，下载名字以「win-x64.zip」结尾的那个文件' +
    (d.asset ? '（现在最新的是 ' + d.asset + (d.size_mb ? '，约 ' + d.size_mb + ' MB' : '') + '）' : '（一百多 MB）') +
    '。已经下好了就跳过这一步。不要下「Source code」，那是源码，用不了。\n\n' +
    '② 放进「导入」文件夹：点下面的「打开导入文件夹」，把这个压缩包放进去，不用解压（放解压出来的整个文件夹也行）。「导入」文件夹在：\n' + d.dir + '\n\n' +
    '③ 点「开始导入」：只取出里面的 server 文件夹（模拟程序），原样使用，不改它；先试算一场确认能用，通过了才用' + (sync ? '，旧版留着' : '') + '。导入好以后这个压缩包可以删掉。\n\n' +
    '许可证：' + d.license_name + '\n' + d.license_url + '\n点「开始导入」就是同意这个许可证。';
  for (;;){
    const now = await api('/api/sim/import_info');
    const i = await pickBox(steps + (now.found ? '\n\n「导入」里已经有：' + now.found : '\n\n「导入」里现在还没有包。'), ['打开导入文件夹', '开始导入'], 1);
    if (i < 0) return;
    if (i === 0){
      const o = await api('/api/sim/import_open', {});
      if (o.msg) await tellBox(o.msg);
      continue;
    }
    const x = await api('/api/sim/import', {});
    if (!x.ok){ await tellBox(x.msg || '没导入成'); continue; }
    simRefresh();
    return;
  }
}
function simSync(){ return simDownload(true); }
async function simFolder(){ const r = await api('/api/sim/folder', {path: $('simfolder').value}); if (r.msg) await tellBox(r.msg); loadSim(); }
async function simRestart(){ const r = await api('/api/sim/restart', {}); if (!r.ok && r.msg) await tellBox(r.msg); simRefresh(); }

// ---- 每隔一会儿问后台一次 ----
async function poll(){
  if (gone || !menu) return;
  let s;
  try { s = await api('/api/state?since=' + next); miss = 0; }
  catch (e) { if (++miss >= 4){ $('status').className = 'bad'; $('what').textContent = '后台不在了'; $('doing').textContent = '关掉这个窗口，重新双击启动。'; } return; }
  const log = $('log'), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const old = log.querySelector('.tail'); if (old) old.remove();
  if (s.lines.length) log.insertAdjacentText('beforeend', s.lines.join('\n') + '\n');
  if (s.tail){ const sp = document.createElement('span'); sp.className = 'tail'; sp.textContent = s.tail; log.appendChild(sp); }
  next = s.next;
  if (stick) log.scrollTop = log.scrollHeight;
  running = s.running;
  const bad = !running && s.last && (s.why || s.last.indexOf('正常') < 0);
  const hand = running && !!(s.facts || {}).hand;
  const sst = running ? null : simStatus(s.sim);      // 模拟程序没好：最上面写明（正在热身之类），功能都点不了
  $('status').className = running ? ((s.asking || hand) ? 'ask' : 'run') : sst ? sst.cls : (bad ? 'bad' : '');
  $('what').textContent = running ? (s.asking ? '在问你' : hand ? '等你动手' : '正在运行') + '：' + s.name + '（' + fmt(s.seconds) + '）' : sst ? sst.what : (s.last ? '上一项' : '空闲');
  $('doing').textContent = running ? (s.asking ? '等你回答——在下面选一个' : hand ? '有个画面认不出来——请到模拟器里手动点过去，我会接着跑' : (s.doing || '……')) : sst ? sst.doing : (s.last ? (s.why ? s.why + '　' : '') + s.last : '点「开始」');
  $('doing').title = $('doing').textContent;
  $('bstop').style.display = running ? '' : 'none';
  $('bforce').style.display = running && s.stop_asked ? '' : 'none';
  drawAsk(s);
  drawChips(s.facts || {});
  drawSimLine(s.sim);
  chipRow();
  if (s.restart){ restartNow(); return; }
  if (!!s.first !== firstRun){ firstRun = !!s.first; drawFirst(); }
  if ($('simcard').open && s.sim && (s.sim.job || s.sim.state !== (simInfo || {}).state)) loadSim();
  if (wasRunning && !running){ loadStats(); loadAccounts(); }
  wasRunning = running;
  setButtons();
}
window.addEventListener('pagehide', () => { if (!gone) navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(T), '{}'); });
(async () => {
  const u = '/logo.png?t=' + encodeURIComponent(T);
  $('logo').src = u;
  const l = document.createElement('link'); l.rel = 'icon'; l.type = 'image/png'; l.href = u; document.head.appendChild(l);
  try { if (localStorage.getItem('xlnpcr_detail') === '1') detail(true); } catch (e) {}
  menu = await api('/api/menu');
  firstRun = !!menu.first_run;
  acc = menu.accounts || null;
  drawFirst(); drawHero(); drawLists(); drawScan(); loadStats(); drawSimLine(menu.sim); poll(); setInterval(poll, 450);
  startupPopups();
})();
