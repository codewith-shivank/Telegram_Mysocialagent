/* Design-preview interactions. Never reads or writes the bot's configuration. */
'use strict';
const page = document.body.dataset.panel;
const byId = id => document.getElementById(id);
function read(key, fallback) { try { return JSON.parse(localStorage.getItem('northstar:' + key)) ?? fallback; } catch { return fallback; } }
function save(key, value) { try { localStorage.setItem('northstar:' + key, JSON.stringify(value)); return true; } catch { return false; } }
function navigate(panel) { if (parent !== window) parent.postMessage({type:'northstar:navigate', panel}, location.origin); else location.href = panel + '.html'; }
async function copy(text, feedback) { try { await navigator.clipboard.writeText(text); feedback('Copied to clipboard.'); } catch { feedback('Clipboard unavailable. Select and copy the preview text manually.'); } }
function wire(fragment, callback) { document.querySelectorAll('button').forEach(b => { if (b.textContent.includes(fragment)) b.onclick = callback; }); }
wire('Back to Panel', () => navigate('monitor'));
if (page === 'monitor') {
  const originalPanel = window.showPanel;
  function content(title) { originalPanel('targets'); byId('sec-title').textContent = title; const node = byId('sec-content'); node.replaceChildren(); return node; }
  function paragraph(node, text) { const p = document.createElement('p'); p.textContent = text; node.append(p); }
  function button(node, text, callback) { const b = document.createElement('button'); b.textContent = text; b.className = 'bg-telegram-button rounded px-3 py-2'; b.onclick = callback; node.append(b); }
  window.showPanel = key => {
    const observed=Object.values(read('targets',{}));
    byId('card-watching').textContent=observed.length+' / 999999';
    byId('card-live').textContent=observed.filter(s=>s==='ACTIVE').length;
    byId('card-down').textContent=observed.filter(s=>s==='UNAVAILABLE').length;
    document.querySelectorAll('#bot-message-body span').forEach(span=>{
      if(span.children.length===0&&span.textContent.startsWith('Monitoring ·'))span.textContent='Monitoring · '+observed.length+' / 999999';
      for(const [label,status] of [['Live','ACTIVE'],['Unknown','UNKNOWN'],['Down','UNAVAILABLE']]){
        for(const child of span.childNodes)if(child.nodeType===3&&new RegExp('^\\s*'+label+':').test(child.textContent))child.textContent=' '+label+': '+observed.filter(s=>s===status).length;
      }
    });
    if (key === 'commands') return navigate('commands');
    if (key === 'add') {
      const node = content('＋ Add preview target');
      paragraph(node, 'Saved locally as a manual observation. No social network requests are made.');
      const form = document.createElement('form'); const input = document.createElement('input'); input.placeholder = '@username'; input.required = true; input.maxLength = 31; input.setAttribute('aria-label','Target username'); input.className = 'w-full bg-card-obsidian rounded';
      const status = document.createElement('select'); status.setAttribute('aria-label','Observed status'); status.className = 'w-full bg-card-obsidian rounded';
      ['UNKNOWN','ACTIVE','UNAVAILABLE'].forEach(value => status.add(new Option(value,value)));
      form.append(input,status); const submit = document.createElement('button'); submit.textContent = 'Save target'; submit.type = 'submit'; form.append(submit); node.append(form);
      form.onsubmit = e => { e.preventDefault(); const name = input.value.trim().replace(/^@/,''); if(!/^[A-Za-z0-9._]{1,30}$/.test(name)){input.setCustomValidity('Use 1–30 letters, numbers, dots or underscores.');input.reportValidity();return;} const targets=read('targets',{});targets[name]=status.value;if(save('targets',targets))showPanel('targets');else paragraph(node,'Browser storage unavailable; target was not saved.'); }; input.oninput=()=>input.setCustomValidity(''); return;
    }
    if (key === 'targets') {
      const node = content('My preview targets'); const targets = read('targets',{});
      if(!Object.keys(targets).length) paragraph(node,'Your preview watchlist is empty.');
      Object.entries(targets).forEach(([name,status])=>{paragraph(node,'@'+name+' · '+status);button(node,'Remove @'+name,()=>{delete targets[name];if(save('targets',targets))showPanel('targets');else paragraph(node,'Storage unavailable; could not remove target.');});});
      button(node,'＋ Add target',()=>showPanel('add'));return;
    }
    if (key === 'notifications') { const node=content('Preview notifications');const on=read('alerts',true);paragraph(node,'Preview preference: '+(on?'enabled':'muted')+'. The browser does not deliver bot alerts.');button(node,on?'Mute':'Enable',()=>{save('alerts',!on);showPanel('notifications');});return; }
    if (key === 'settings') {const node=content('Preview settings');paragraph(node,'Command settings are saved in this browser. Configure the real bot through /cmd in Telegram.');button(node,'Commands',()=>navigate('commands'));button(node,'Environment recovery',()=>navigate('recovery'));return;}
    if (key === 'extras') {const node=content('Extras & tools');button(node,'Diagnostics',()=>navigate('diagnostics'));button(node,'Environment recovery',()=>navigate('recovery'));return;}
    if (key === 'support') {const node=content('Support');paragraph(node,'Use /help in Telegram for commands. Open diagnostics to check the running bot, or edit .env.telegram locally for startup problems.');button(node,'Diagnostics preview',()=>navigate('diagnostics'));return;}
    if (key === 'invite') {const node=content('Invite');paragraph(node,'Open Invite in the Telegram bot to obtain its actual link. No referral rewards are configured.');return;}
    originalPanel(key);
  };
  window.refreshStatus=()=>{byId('sys-latency').textContent='Preview · offline';showPanel('dashboard');};
  byId('sys-latency').textContent='Preview · offline';
  showPanel('dashboard');
}
if (page === 'commands') {
  let interval = 30;
  const checks = () => [...document.querySelectorAll('[data-cmd]')];
  const selectInterval = window.setIntervalOpt;
  window.setIntervalOpt=(btn,value)=>{interval=parseInt(value,10);selectInterval(btn,value);showToast('Preview polling interval: '+value+'. Save Changes to keep it locally.');};
  function restore(data){checks().forEach(c=>c.checked=data.commands.includes(c.dataset.cmd));interval=data.interval;const btn=[...document.querySelectorAll('.interval-btn')].find(b=>parseInt(b.textContent,10)===interval);if(btn)selectInterval(btn,interval+'s');updateCommands();}
  restore(read('config',{commands:checks().map(c=>c.dataset.cmd),interval:30}));byId('config-toast').hidden=true;
  wire('Save Changes',()=>showToast(save('config',{commands:checks().filter(c=>c.checked).map(c=>c.dataset.cmd),interval})?'Preview configuration saved in this browser.':'Could not save: browser storage unavailable.'));
  window.copyBotFather=()=>copy(byId('botfather-preview').textContent,showToast);
  window.resetDefaults=()=>{restore({commands:checks().map(c=>c.dataset.cmd),interval:30});showToast('Defaults restored. Save Changes to keep them.');};
}
if (page === 'recovery') {
  byId('env-token').placeholder='Preview only — do not enter a real token';
  function envText(mask){return 'TELEGRAM_BOT_TOKEN='+(mask?'[REDACTED]':byId('env-token').value.trim())+'\nTELEGRAM_ADMIN_ID='+byId('env-owner').value.trim()+'\nTELEGRAM_DATABASE_PATH='+byId('env-db').value.trim()+'\nBOT_TIMEZONE=Asia/Kolkata';}
  byId('env-db').value='private-data/telegram.db';
  window.syncEnv=()=>{byId('env-preview').textContent=envText(true);const badge=byId('env-status-badge');badge.querySelector('span').textContent='UNVALIDATED';};
  window.validateKeys=()=>{const valid=/^[1-9]\d*:[A-Za-z0-9_-]{20,}$/.test(byId('env-token').value.trim())&&/^[1-9]\d*$/.test(byId('env-owner').value.trim())&&!!byId('env-db').value.trim()&&!/[\r\n]/.test(byId('env-db').value);byId('env-status-badge').querySelector('span').textContent=valid?'FORMAT OK':'INVALID';showEnvToast(valid?'Format valid only. Credentials have not been verified with Telegram.':'Enter a valid token format, numeric owner ID and database path.');};
  window.copyEnv=()=>copy(envText(false),showEnvToast);
  wire('Test Bot Ping',()=>showEnvToast('Preview is not connected. Use Test Bot Ping in Telegram /recover env for a real API check.'));
  byId('env-interval').disabled=true;byId('env-interval').title='Configure Telegram polling in /cmd. Instagram checks use a separate interval.';
  byId('env-webhook').disabled=true;byId('env-webhook').placeholder='Bot uses long polling';syncEnv();
}
if (page === 'diagnostics') {
  const samples=[...document.querySelectorAll('.log-row')].map(row=>row.cloneNode(true));
  const container=samples.length?document.querySelector('.log-row').parentNode:null;
  function counts(){const rows=[...document.querySelectorAll('.log-row')];document.querySelectorAll('.log-filter').forEach((b,i)=>{const levels=['all','err','warn','info'];b.textContent=['All','Err','Warn','Info'][i]+' ('+rows.filter(r=>i===0||r.dataset.level===levels[i]).length+')';});const badge=[...document.querySelectorAll('span')].find(n=>/^\d+ ERRORS$/.test(n.textContent.trim()));if(badge)badge.textContent=rows.filter(r=>r.dataset.level==='err').length+' ERRORS';}
  wire('Clear Logs',()=>{document.querySelectorAll('.log-row').forEach(r=>r.remove());counts();showDiagToast('Preview entries cleared. Real bot logs are unchanged.');});
  wire('Re-run Check',()=>{document.querySelectorAll('.log-row').forEach(r=>r.remove());samples.forEach(r=>container.append(r.cloneNode(true)));counts();filterLogs(document.querySelector('.log-filter'),'all');showDiagToast('Sample entries restored. Run /logs in Telegram for real diagnostics.');});
  wire('Env Recovery',()=>navigate('recovery'));counts();
}
