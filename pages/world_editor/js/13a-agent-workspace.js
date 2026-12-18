/* Agent detail and executor settings share the existing editor's authenticated API. */
const agentExecutorNames = { astrbot: "AstrBot 官方 Agent", codex: "Codex", dsh: "DeepSeek Harness", agy: "Antigravity" };
const _executorSvgUri = (svg) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
const agentExecutorIcons = {
  astrbot: _executorSvgUri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><g transform="translate(0.8 0.9)"><g transform="translate(0 32)"><path d="m246.3 328.1-17.8 41.2c-6.4 14.8-26.9 14.8-33.3 0l-17.8-41.2c-14.9-34.2-41.8-61.4-75.3-76.3l-48.8-21.6c-14.7-6.5-14.7-27.9 0-34.4l47.2-21c34.4-15.3 61.7-43.5 76.4-78.8l18-43.7c6.3-15.2 27.3-15.2 33.6 0l18 43.7c14.7 35.3 42 63.6 76.4 78.8l47.2 21c14.7 6.5 14.7 27.9 0 34.4l-48.8 21.6c-33.5 14.8-60.4 42.1-75.3 76.2z" fill="#2f86bd" transform="translate(0 35)"/><path d="m402.2 449.3-5.3 12.2c-3.5 7.9-14.4 7.9-17.9 0l-5.3-12.2c-8.4-19.3-23.6-34.6-42.4-43l-15.4-6.9c-7.9-3.5-7.9-14.9 0-18.4l14.5-6.5c19.4-8.6 34.8-24.5 43.1-44.5l5.4-13.1c3.4-8.1 14.6-8.1 18 0l5.4 13.1c8.3 19.9 23.7 35.8 43.1 44.5l14.5 6.5c7.9 3.5 7.9 14.9 0 18.4l-15.4 6.9c-19 8.3-34.1 23.7-42.5 43z" fill="#2f86bd" transform="matrix(0.95 0 0 0.95 22 -278)"/></g></g></svg>'
  ),
  codex: _executorSvgUri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#111827" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11.217 19.384a3.501 3.501 0 0 0 6.783 -1.217v-5.167l-6 -3.35"/><path d="M5.214 15.014a3.501 3.501 0 0 0 4.446 5.266l4.34 -2.534v-6.946"/><path d="M6 7.63c-1.391 -.236 -2.787 .395 -3.534 1.689a3.474 3.474 0 0 0 1.271 4.745l4.263 2.514l6 -3.348"/><path d="M12.783 4.616a3.501 3.501 0 0 0 -6.783 1.217v5.067l6 3.45"/><path d="M18.786 8.986a3.501 3.501 0 0 0 -4.446 -5.266l-4.34 2.534v6.946"/><path d="M18 16.302c1.391 .236 2.787 -.395 3.534 -1.689a3.474 3.474 0 0 0 -1.271 -4.745l-4.308 -2.514l-5.955 3.42"/></svg>'
  ),
  dsh: _executorSvgUri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="#4D6BFE" d="M23.748 4.482c-.254-.124-.364.113-.512.234-.051.039-.094.09-.137.136-.372.397-.806.657-1.373.626-.829-.046-1.537.214-2.163.848-.133-.782-.575-1.248-1.247-1.548-.352-.156-.708-.311-.955-.65-.172-.241-.219-.51-.305-.774-.055-.16-.11-.323-.293-.35-.2-.031-.278.136-.356.276-.313.572-.434 1.202-.422 1.84.027 1.436.633 2.58 1.838 3.393.137.093.172.187.129.323-.082.28-.18.552-.266.833-.055.179-.137.217-.329.14a5.526 5.526 0 0 1-1.736-1.18c-.857-.828-1.631-1.742-2.597-2.458a11.365 11.365 0 0 0-.689-.471c-.985-.957.13-1.743.388-1.836.27-.098.093-.432-.779-.428-.872.004-1.67.295-2.687.684a3.055 3.055 0 0 1-.465.137 9.597 9.597 0 0 0-2.883-.102c-1.885.21-3.39 1.102-4.497 2.623C.082 8.606-.231 10.684.152 12.85c.403 2.284 1.569 4.175 3.36 5.653 1.858 1.533 3.997 2.284 6.438 2.14 1.482-.085 3.133-.284 4.994-1.86.47.234.962.327 1.78.397.63.059 1.236-.03 1.705-.128.735-.156.684-.837.419-.961-2.155-1.004-1.682-.595-2.113-.926 1.096-1.296 2.746-2.642 3.392-7.003.05-.347.007-.565 0-.845-.004-.17.035-.237.23-.256a4.173 4.173 0 0 0 1.545-.475c1.396-.763 1.96-2.015 2.093-3.517.02-.23-.004-.467-.247-.588zM11.581 18c-2.089-1.642-3.102-2.183-3.52-2.16-.392.024-.321.471-.235.763.09.288.207.486.371.739.114.167.192.416-.113.603-.673.416-1.842-.14-1.897-.167-1.361-.802-2.5-1.86-3.301-3.307-.774-1.393-1.224-2.887-1.298-4.482-.02-.386.093-.522.477-.592a4.696 4.696 0 0 1 1.529-.039c2.132.312 3.946 1.265 5.468 2.774.868.86 1.525 1.887 2.202 2.891.72 1.066 1.494 2.082 2.48 2.914.348.292.625.514.891.677-.802.09-2.14.11-3.054-.614zm1-6.44a.306.306 0 0 1 .415-.287.302.302 0 0 1 .2.288.306.306 0 0 1-.31.307.303.303 0 0 1-.304-.308zm3.11 1.596c-.2.081-.399.151-.59.16a1.245 1.245 0 0 1-.798-.254c-.274-.23-.47-.358-.552-.758z"/></svg>'
  ),
  agy: _executorSvgUri(
    '<svg viewBox="0 0 136 136" fill="none" xmlns="http://www.w3.org/2000/svg"><g transform="translate(12 10)"><path d="M89.6992 93.695C94.3659 97.195 101.366 94.8617 94.9492 88.445C75.6992 69.7783 79.7825 18.445 55.8659 18.445C31.9492 18.445 36.0325 69.7783 16.7825 88.445C9.78251 95.445 17.3658 97.195 22.0325 93.695C40.1159 81.445 38.9492 59.8617 55.8659 59.8617C72.7825 59.8617 71.6159 81.445 89.6992 93.695Z" fill="#3186FF"/><mask id="ag_fav_m" style="mask-type:alpha" maskUnits="userSpaceOnUse" x="13" y="18" width="85" height="78"><path d="M89.6992 93.695C94.3659 97.195 101.366 94.8617 94.9492 88.445C75.6992 69.7783 79.7825 18.445 55.8659 18.445C31.9492 18.445 36.0325 69.7783 16.7825 88.445C9.78251 95.445 17.3658 97.195 22.0325 93.695C40.1159 81.445 38.9492 59.8617 55.8659 59.8617C72.7825 59.8617 71.6159 81.445 89.6992 93.695Z" fill="black"/></mask><g mask="url(#ag_fav_m)"><g filter="url(#ag_fav_f0)"><ellipse cx="22.7873" cy="26.8098" rx="22.7873" ry="26.8098" transform="matrix(-0.112784 0.99362 -0.99362 -0.112781 66.2473 -15.5344)" fill="#FFE432"/></g><g filter="url(#ag_fav_f1)"><ellipse cx="96.491" cy="35.1231" rx="29.5007" ry="30.1492" transform="rotate(76.9243 96.491 35.1231)" fill="#FC413D"/></g><g filter="url(#ag_fav_f2)"><ellipse cx="9.02988" cy="41.6647" rx="30.832" ry="39.9417" transform="rotate(74.1257 9.02988 41.6647)" fill="#00B95C"/></g><g filter="url(#ag_fav_f3)"><ellipse cx="11.2212" cy="42.8915" rx="30.22" ry="33.2695" transform="rotate(45.6065 11.2212 42.8915)" fill="#00B95C"/></g><g filter="url(#ag_fav_f4)"><ellipse cx="75.7546" cy="104.822" rx="29.0177" ry="27.943" transform="rotate(76.9243 75.7546 104.822)" fill="#3186FF"/></g><g filter="url(#ag_fav_f5)"><ellipse cx="33.5661" cy="35.4043" rx="33.5661" ry="35.4043" transform="matrix(-0.409539 0.912293 -0.912294 -0.409537 101.25 -15.1674)" fill="#FBBC04"/></g><g filter="url(#ag_fav_f6)"><path d="M2.56802 149.695C-15.8116 142.48 15.5987 83.1163 23.4093 63.2203C31.22 43.3244 52.4514 33.0447 70.831 40.26C89.2107 47.4753 110.996 87.2162 103.185 107.112C95.3742 127.008 20.9477 156.91 2.56802 149.695Z" fill="#3186FF"/></g><g filter="url(#ag_fav_f7)"><path d="M113.934 75.8079C109.013 81.5509 96.1724 78.6224 85.253 69.2667C74.3335 59.911 69.4704 47.6711 74.391 41.928C79.3116 36.185 92.1525 39.1136 103.072 48.4692C113.991 57.8249 118.855 70.0648 113.934 75.8079Z" fill="#749BFF"/></g><g filter="url(#ag_fav_f8)"><ellipse cx="92.611" cy="23.7962" rx="44.2411" ry="27.5016" transform="rotate(34.0763 92.611 23.7962)" fill="#FC413D"/></g><g filter="url(#ag_fav_f9)"><ellipse cx="23.4949" cy="29.5887" rx="23.7071" ry="13.7869" transform="rotate(112.516 23.4949 29.5887)" fill="#FFEE48"/></g></g></g><defs><filter id="ag_fav_f0" x="2.49348" y="-26.5423" width="69.0899" height="61.2525" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="3.89034"/></filter><filter id="ag_fav_f1" x="28.7524" y="-32.0333" width="135.477" height="134.313" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="18.8078"/></filter><filter id="ag_fav_f2" x="-62.2884" y="-21.9253" width="142.637" height="127.18" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="15.9884"/></filter><filter id="ag_fav_f3" x="-52.5697" y="-20.8346" width="127.582" height="127.452" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="15.9884"/></filter><filter id="ag_fav_f4" x="17.3619" y="45.4646" width="116.786" height="118.715" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="15.1937"/></filter><filter id="ag_fav_f5" x="-7.44765" y="-60.4737" width="125.303" height="122.858" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="13.7698"/></filter><filter id="ag_fav_f6" x="-27.7086" y="13.3597" width="157.119" height="162.029" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="12.297"/></filter><filter id="ag_fav_f7" x="50.4638" y="16.981" width="87.3973" height="83.7738" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="11.0036"/></filter><filter id="ag_fav_f8" x="34.2604" y="-28.457" width="116.701" height="104.506" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="9.29385"/></filter><filter id="ag_fav_f9" x="-15.1522" y="-15.9493" width="77.2941" height="91.076" filterUnits="userSpaceOnUse" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="11.5027"/></filter></defs></svg>'
  ),
};

function fillExecutorAvatar(avatar, executorId, label) {
  if (!avatar) return;
  const src = agentExecutorIcons[executorId];
  if (!src) {
    avatar.classList.remove("is-executor-icon");
    delete avatar.dataset.executor;
    fillHeroAvatar(avatar, "", label);
    return;
  }
  avatar.replaceChildren();
  avatar.classList.remove("photo");
  avatar.style.backgroundImage = "";
  avatar.classList.add("is-executor-icon");
  avatar.dataset.executor = executorId;
  avatar.title = label || executorId;
  const img = new Image();
  img.className = "agent-avatar-icon";
  img.alt = "";
  img.setAttribute("aria-hidden", "true");
  img.src = src;
  avatar.appendChild(img);
}
let agentTraceRoute = null;

function agentTraceButton(label, onClick, cls = "ghost small") {
  const button = el("button", cls, label);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

function closeAgentTrace(restoreFocus = true) {
  const route = agentTraceRoute;
  clearTimeout(route?.clock);
  agentTraceRoute = null;
  $("agent-work")?.classList.remove("hidden");
  const detail = $("agent-task-detail");
  detail?.classList.add("hidden");
  detail?.replaceChildren();
  if (restoreFocus) {
    const target = route?.trigger;
    if (target?.isConnected) target.focus();
    else $("agent-work")?.querySelector("button")?.focus();
  }
}

function agentThreads(items) {
  const groups = new Map();
  for (const item of items) {
    const key = `${item.session}:${item.chain_root || item.id}`;
    if (!groups.has(key)) groups.set(key, {...item});
    if (item.id === item.chain_root) groups.get(key).goal = item.goal;
  }
  return [...groups.values()];
}

function agentSelect(title, entries, value) {
  const control = el('select', '');
  control.setAttribute('aria-label', title);
  for (const [id, name] of Object.entries(entries)) {
    const opt = el('option', '', name);
    opt.value = id;
    control.appendChild(opt);
  }
  control.value = value;
  return control;
}

function agentField(title, control) {
  const label = el('label', 'agent-field');
  label.append(el('span', '', title), control);
  return label;
}

function agentHistory(route, items) {
  const rail = el('aside', 'card agent-rail');
  const input = el('input', '');
  input.type = 'search'; input.placeholder = '搜索委托或发起人 ID';
  input.setAttribute('aria-label', input.placeholder);
  const executor = agentSelect('执行器筛选', {'':'全部执行器', ...agentExecutorNames}, '');
  const status = agentSelect('状态筛选', {'':'全部状态', ...Object.fromEntries(items.map(x => [x.status, x.status_label]))}, '');
  const date = el('input', ''); date.type = 'date'; date.setAttribute('aria-label', '按日期筛选');
  const list = el('div', 'agent-thread-list');
  const filters = el('details', '');
  filters.append(el('summary', '', '筛选历史'), executor, status, date);
  rail.append(el('h3', '', '最近委托'), input, filters, list);
  const render = () => {
    list.replaceChildren();
    let day = '';
    for (const item of agentThreads(items)) {
      const at = new Date(item.started_at * 1000);
      if ((executor.value && item.executor_id !== executor.value) || (status.value && item.status !== status.value)
          || (date.value && at.toDateString() !== new Date(date.value + 'T00:00:00').toDateString())
          || !`${item.goal} ${item.initiator}`.toLowerCase().includes(input.value.trim().toLowerCase())) continue;
      const group = at.toLocaleDateString();
      if (group !== day) {
        day = group;
        list.appendChild(el('div','agent-history-day muted',day));
      }
      const row = agentTraceButton('', () => openAgentTrace(item, route.trigger), 'ghost agent-thread');
      row.append(el('strong', '', item.goal), el('small', 'muted', `${at.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})} · ${agentExecutorNames[item.executor_id] || 'Agent'} · ${item.status_label}`));
      if (item.chain_root === route.root && item.session === route.session) row.setAttribute('aria-current', 'true');
      list.appendChild(row);
    }
    if (!list.children.length) list.appendChild(el('p', 'muted', '没有匹配的委托'));
  };
  [input, executor, status, date].forEach(field => field.addEventListener('input', render));
  render();
  return rail;
}

// A deliberately small Markdown subset. Never interpret HTML, links or remote images from an executor.
function agentText(text) {
  const box = el('div', 'agent-rich');
  String(text || '').split('```').forEach((part, i) => {
    if (i % 2) {
      const code = el('pre', 'agent-code');
      for (const word of part.split(/(\b(?:const|def|let|function|return|class|if|else|import|from|true|false|null|async|await)\b)/g)) {
        code.appendChild(el('span', /^(const|def|let|function|return|class|if|else|import|from|true|false|null|async|await)$/.test(word) ? 'agent-keyword' : '', word));
      }
      box.appendChild(code);
    } else {
      for (const line of part.split('\n')) {
        const para = el(/^#{1,4} /.test(line) ? 'strong' : 'div', '');
        line.replace(/^#{1,4} /, '').split(/(\*\*[^*]+\*\*|`[^`]+`)/g).forEach((bit, n) => {
          if (n % 2) para.appendChild(el(bit[0] === '`' ? 'code' : 'strong', '', bit.slice(bit[0] === '`' ? 1 : 2, bit[0] === '`' ? -1 : -2)));
          else para.append(bit);
        });
        box.appendChild(para);
      }
    }
  });
  return box;
}

// A returned text bundle is a reply, not proof that its files were saved or accepted.
function agentBundle(body, key) {
  let value;
  try { value = JSON.parse(body); } catch { return null; }
  const files = Array.isArray(value) ? value : [value];
  if (!files.length || files.length > 8 || !files.every(f => f && typeof f.name === 'string' &&
      typeof f.content === 'string' && Object.keys(f).length === 2)) return null;
  const box = el('div','agent-rich');
  box.appendChild(el('strong','',`返回的文件正文 · ${files.length} 份`));
  for (const file of files) {
    const entry = el('details','agent-file-line');
    entry.dataset.key = `${key}-file-${box.childElementCount}`;
    entry.append(el('summary','',file.name), el('pre','agent-code',file.content));
    box.appendChild(entry);
  }
  return box;
}

// 工作台的 /state 已包含她自己的 QQ 和名片。会话组共享身份，不能借用其他组的快照。
function agentPersona(task) {
  const status = ui.status;
  const scope = status?.session_id;
  const group = scope && groupOwning(scope);
  const same = scope && (scope === task.session || group?.sessions?.includes(task.session));
  const name = same && (String(status.nickname_base || '').trim() || String(status.nickname || '').trim());
  const self = same && String(status.self_id || '').trim();
  return {label:name || String(ui.config.world.bot_name || '').trim() || pronoun(),
    qq:self || String(task.self_id || '').trim()};
}

function agentAttachments(route, task, msg, files) {
  const wrap = el('div','agent-chat-files');
  const open = async (params, file, image) => {
    const download = async () => {
      const args = {...params, file:'download'};
      if (ui.token) args.token = ui.token;
      try { await bridge.download('agent/tasks/detail',args,file.name); }
      catch { toast('无法下载，请检查附件是否仍然有效。','warn'); }
    };
    if (!image) return download();
    const dialog = el('dialog','agent-file-preview');
    const img = new Image(); img.alt = file.name;
    const close = agentTraceButton('关闭',()=>dialog.close());
    dialog.append(img,el('span','',file.name),agentTraceButton('下载原图',download),close);
    dialog.addEventListener('close',()=>dialog.remove(),{once:true});
    dialog.addEventListener('click',event=>{if (event.target===dialog) dialog.close();});
    document.body.appendChild(dialog); dialog.showModal();
    try {
      const res = await apiGet('agent/tasks/detail',{...params,file:'preview'});
      if (!res.ok || !res.src) throw new Error();
      img.src = res.src;
    } catch { img.alt='图片暂不可用'; }
  };
  for (const file of files) {
    const args = {scope:route.scope,session:route.session,task_id:task.id,
      ...(msg.kind==='prompt' ? {input:String(file.index),seq:msg.seq} : {artifact:file.id})};
    const image = file.kind==='image' || file.mime?.startsWith('image/');
    const button = agentTraceButton('',()=>open(args,file,image),'ghost agent-chat-file');
    button.title = `${image ? '查看' : '下载'} ${file.name}`;
    const bytes = file.size ?? file.size_bytes;
    const size = bytes<1024 ? `${bytes} B` : bytes<1048576 ? `${(bytes/1024).toFixed(1)} KB` : `${(bytes/1048576).toFixed(1)} MB`;
    const info = el('span',''); info.append(el('strong','',file.name),el('small','muted',size));
    if (image) {
      button.classList.add('is-image');
      const img = new Image(); img.alt='图片'; button.appendChild(img);
      const show = async () => {
        try {
          const data = await apiGet('agent/tasks/detail',{...args,file:'thumb'});
          if (!data.ok || !data.src) throw new Error();
          img.src = data.src;
        } catch { img.alt='预览不可用'; }
      };
      const observer = new IntersectionObserver(entries=>{
        if (entries[0].isIntersecting) {observer.disconnect();show();}
      });
      observer.observe(img);
    } else button.appendChild(el('b','',file.name.includes('.') ? file.name.split('.').pop().slice(0,5).toUpperCase() : '文件'));
    button.appendChild(info); wrap.appendChild(button);
  }
  return wrap;
}


function agentBubble(message, task, route, files = []) {
  const prompt = message.kind === 'prompt';
  const {label, qq} = prompt ? agentPersona(task) : {label:agentExecutorNames[task.executor_id] || 'Agent', qq:''};
  const bubble = el('article', `agent-trace-message ${prompt ? 'is-solis' : 'is-agent'}`);
  const by = el('div', 'agent-by');
  const avatar = el('span', 'agent-avatar');
  if (prompt) fillHeroAvatar(avatar, qq, label);
  else fillExecutorAvatar(avatar, task.executor_id, label);
  by.append(avatar, el('strong','', label), el('small','muted',agentTraceTime(message.at)),
    agentTraceButton('复制', () => copyPlainText(message.body)));
  bubble.appendChild(by);
  if (prompt && files.length) bubble.appendChild(agentAttachments(route, task, message, files));
  if (prompt) bubble.appendChild(agentText(message.supplement || (message.step > 1 && task.executor_id === 'astrbot' ? message.body : task.goal)));
  const key = `${task.id}-${message.seq}`;
  const bundle = !prompt && task.executor_id === 'codex' && agentBundle(message.body, key);
  if (bundle) bubble.appendChild(bundle);
  if (prompt || bundle || message.body.length > 900) {
    if (!prompt && !bundle) bubble.appendChild(el('div', 'agent-rich', message.body.slice(0, 280) + '…'));
    const more = el('details', '');
    more.dataset.key = key;
    more.append(el('summary', '', prompt ? '查看实际提示词' : bundle ? '查看原始回复' : '展开完整回复'),
      prompt || bundle ? el('pre', '', message.body) : agentText(message.body));
    bubble.appendChild(more);
  } else bubble.appendChild(agentText(message.body));
  if (message.truncated) bubble.appendChild(el('small', 'muted', '记录已截断'));
  if (!prompt && files.length) bubble.appendChild(agentAttachments(route, task, message, files));
  return bubble;
}

const agentReviewLabels = {reviewed:'验收通过',delegated:'已要求返工',clarify:'已追问',reject:'验收未通过',notice:'状态通知',invalid:'成品无效',unconfirmed:'尚未确认'};
const agentDeliveryLabels = {grouped:'随任务组汇报',delivered:'已送达',reviewing:'验收中',delegated:'已追派',pending_delivery:'等待投递',fallback_pending:'等待状态通知',
  accepted:'接口已接受',partial:'部分投出',unknown:'投递结果未知',blocked:'未发送',retrying:'正在补发',failed:'未投出'};
const agentPendingDelivery = new Set(['reviewing','pending_delivery','fallback_pending','retrying']);
const agentAttachmentLabels = {withheld:'按要求不发送',not_sent:'未发送',accepted:'已受理',partial:'部分已受理',unconfirmed:'投递未确认'};
function agentAttachmentSummary(delivery) {
  const label = agentAttachmentLabels[delivery?.attachment_status];
  return label ? `附件${label}` : '';
}

const agentStepLabels = {ok:'完成', failed:'失败', timeout:'超时', interrupted:'中断', partial:'部分完成', unknown:'结果未知'};

function agentTraceTool(task, name) {
  if (task.executor_id === 'dsh') {
    if (name === 'web_search') return '联网搜索';
    if (name === 'web_fetch') return '读取网页';
  }
  return agentToolDisplayName(name);
}

function agentFailureLabel(task) {
  const labels = {
    handoff_failed:'无法核实交接资料', dependency_failed:'前置任务未通过验收',
    dsh_quota_exhausted:'DSH 账户余额不足或额度已用尽', dsh_missing_credential:'DSH 未取得模型凭据',
    local_executor_timeout:'本地执行器超时', local_executor_failed:'本地执行器未正常完成',
    local_executor_launch_failed:'本地执行器启动失败', local_executor_output_limit:'本地执行器输出超限',
    dialogue_unavailable:'原执行会话不可用', artifact_validation_failed:'交付文件未通过检查',
    owner_declined:'主人未批准', extension_declined:'主人未同意续时',
  };
  return Object.hasOwn(labels, task.error) ? labels[task.error] : task.error;
}

// 每轮独立定位。官方执行器先记录可见回复再结束模型请求；工具则按调用开始时间归属，
// 避免并行工具晚返回时挂到下一条回复。正文和事件来自不同表，不能直接比较 seq。
function agentMessageActivity(data, messages, latest) {
  const {task, history, delivery = {}, artifacts = []} = data;
  const groups = messages.map(() => []);
  const entries = [];
  for (const step of task.step_log) {
    if (step.status === 'running') continue; // 活动中的步骤由实时行负责。
    const model = step.tool === '模型请求';
    const start = step.started_at || (step.at && Math.max(0, step.at - step.duration_ms / 1000));
    const at = (model ? step.at : start) || step.at || step.started_at;
    const name = model ? '模型请求' : agentTraceTool(task, step.tool);
    const status = agentStepLabels[step.status] || step.status;
    entries.push({at, label:[name, status, step.duration_ms > 0 && agentDurationText(step.duration_ms)].filter(Boolean).join(' · '),
      title:step.tool, summary:model && step.status === 'ok' ? '' : step.summary, status:step.status});
  }
  const lastReport = history.filter(e => e.kind === 'report').at(-1);
  for (const event of history) {
    const {at, kind, status} = event;
    if (kind === 'artifact' && artifacts.some(file => (status === 'sent' ? file.sent_at : file.created_at) === at)) continue;
    if (latest && event === lastReport && status === delivery.report_status && agentPendingDelivery.has(status)) continue;
    const label = kind === 'task' ? event.status_label || status
      : kind === 'report' ? agentDeliveryLabels[status] || status
      : kind === 'artifact' ? (status === 'sent' ? '附件已发送' : '产物已保存') : `${kind} · ${status}`;
    entries.push({at, label, status, kind});
  }
  for (const file of artifacts) {
    entries.push({at:file.created_at, label:`已保存 · ${file.name} · ${file.size_bytes} B`, file:true});
    if (file.sent) entries.push({at:file.sent_at, label:`已发送 · ${file.name}`, file:true});
  }
  for (const item of entries.sort((a,b) => (a.at || Infinity) - (b.at || Infinity))) {
    const index = item.at ? messages.findLastIndex(m => m.at <= item.at) : messages.length - 1;
    if (index < 0 && data.next) continue; // 尚未加载的对话，翻页后再显示相应步骤。
    const group = groups[Math.max(0, index)];
    const previous = group.at(-1);
    // 连续的同类状态并成一行，保留每个节点的原始时间。
    if (previous && ['task','report'].includes(item.kind) && previous.kind === item.kind) {
      previous.transitions ??= [];
      previous.transitions.push(item);
    } else group.push(item);
  }
  return groups;
}

function agentActivityRow({at, label, status, summary, title, file, kind, transitions = []}) {
  const row = el('div', 'agent-activity');
  if (['failed','timeout','interrupted','blocked','reject','invalid'].includes(status)) row.classList.add('is-error');
  if (file) row.classList.add('is-file');
  if (at > 0) {
    const time = el('time', '', new Date(at * 1000).toLocaleTimeString([], {hour12:false}));
    time.title = agentTraceTime(at);
    row.appendChild(time);
  }
  const prefix = {task:'任务 · ', report:'汇报 · '}[kind] || '';
  const content = el('span', '', prefix + label);
  for (const change of transitions) {
    const part = el('span', ['failed','blocked'].includes(change.status) ? 'is-error' : '', ` → ${change.label}`);
    part.title = agentTraceTime(change.at);
    content.appendChild(part);
  }
  if (title) content.title = title;
  if (summary) content.appendChild(el('span', 'agent-activity-note', summary));
  row.appendChild(content);
  return row;
}

function agentAssignmentInfo(task) {
  const info = el('div', 'agent-assignment-info');
  if (task.plan?.id) info.appendChild(el('div', '', `${task.plan.title} · ${agentQueueDetail(task)}`));
  const permission = task.executor_id === 'astrbot' ? 'AstrBot 工具设置' : agentPermissionNames[task.permission] || '历史配置';
  const source = task.autonomous ? '自主发起' : `发起人 ${task.initiator || '未记录'}`;
  for (const fields of [[source, agentExecutorNames[task.executor_id] || task.executor_id, permission],
    [`来源 ${task.session}`, `任务 ${task.id}`]]) {
    const row = el('div', '');
    for (const field of fields) row.appendChild(el('span', '', field));
    info.appendChild(row);
  }
  return info;
}

function appendAgentOutcome(box, data, latest) {
  const {task, quality = {}, delivery = {}, review} = data;
  const add = (label, summary, status) => box.appendChild(agentActivityRow({label, summary, status}));
  if (task.error) add(task.status === 'cancelled' ? '取消原因' : '执行异常', agentFailureLabel(task), task.status);
  if (review) add(agentReviewLabels[review] || review, '', review);
  for (const issue of quality.issues || []) add('待解决', issue);
  if (quality.fix) add('返工要求', quality.fix);
  if (quality.evidence) add('验收依据', quality.evidence);
  const phase = delivery.report_status;
  if (phase && !(latest && agentPendingDelivery.has(phase)) &&
      !data.history.some(e => e.kind === 'report' && e.status === phase)) {
    add(`汇报 · ${agentDeliveryLabels[phase] || phase}`, '', phase);
  }
  if (delivery.attachment_status && delivery.attachment_status !== 'not_requested') {
    add(`附件 · ${agentAttachmentLabels[delivery.attachment_status] || delivery.attachment_status}`);
  }
  const manual = {confirmed:'已收到',handled:'已另行处理'}[delivery.manual_result];
  if (manual) add(`人工核查 · ${manual}`);
}

// 仅使用执行器已上报的步骤，不从对话正文推测工具、参数或完成度。
function agentLiveProgress({task, delivery}) {
  if (task.done) {
    if (task.error) return null;
    const phase = delivery?.report_status;
    return agentPendingDelivery.has(phase)
      ? {label:agentDeliveryLabels[phase]} : null;
  }
  if (task.status !== 'running') {
    const waiting = {queued:'排队中', waiting_owner:'等待主人审批', waiting_user:'等待用户回复',
      waiting_vw:'等待她回复', resume_ready:'等待继续执行', deferred:'已暂缓'};
    const extra = task.status === 'queued' ? agentQueueDetail(task) : '';
    return {label:[waiting[task.status] || task.status_label, extra].filter(Boolean).join(' · ')};
  }
  // step_log 用固定事件名标识模型请求；工具名复用工作中心的中文目录。
  const isModel = step => step.tool === '模型请求';
  const active = task.step_log.filter(step => step.status === 'running');
  const tools = active.filter(step => !isModel(step));
  const latest = tools.at(-1) || active.at(-1);
  if (tools.length) {
    const name = agentTraceTool(task, latest.tool);
    const count = tools.length > 1 ? `（共 ${tools.length} 项并行）` : '';
    return {label:`正在调用「${name}」${count}`, since:latest.started_at,
      title:tools.map(step => step.tool).join('、'), busy:true};
  }
  const label = latest ? '等待模型响应' : `${agentExecutorNames[task.executor_id] || 'Agent'} 执行中`;
  return {label, since:latest ? latest.started_at : task.started_at, busy:true};
}

function updateAgentProgress(feed, data) {
  const route = agentTraceRoute;
  clearTimeout(route?.clock);
  const line = feed.querySelector('.agent-live-progress');
  if (!line) return;
  const progress = agentLiveProgress(data);
  line.hidden = !progress;
  if (!progress) return;
  line.classList.toggle('is-busy', !!progress.busy);
  line.title = progress.title || '';
  // 轮询只校准宿主时间和当前步骤；用单调时钟补齐两次回执之间的秒数。
  const synced = performance.now();
  const serverTime = Number(data.server_time) || Date.now() / 1000;
  const initial = (serverTime - Number(progress.since)) * 1000;
  const ticking = progress.busy && progress.since > 0 && Number.isFinite(initial);
  const tick = () => {
    if (route !== agentTraceRoute || !line.isConnected) return;
    const ms = Math.max(0, initial + performance.now() - synced);
    const seconds = Math.floor(ms / 1000);
    const duration = seconds >= 3600
      ? `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds / 60) % 60} 分 ${seconds % 60} 秒`
      : agentDurationText(seconds * 1000);
    const elapsed = ticking && seconds > 0 ? `已用 ${duration}` : '';
    const text = [progress.label, elapsed].filter(Boolean).join(' · ');
    if (line.textContent !== text) line.textContent = text;
    if (route && ticking) route.clock = setTimeout(tick, Math.ceil(1000 - ms % 1000));
  };
  tick();
}

// 每条对话独立展开。实时行是摘要本身，不把每次计时更新写入历史。
function agentActivityFold(data, msg, items, {first, last, latest}) {
  const {task} = data;
  const history = el('div', 'agent-activity-list');
  if (first) history.appendChild(agentAssignmentInfo(task));
  for (const item of items) history.appendChild(agentActivityRow(item));
  if (last) appendAgentOutcome(history, data, latest);

  const live = last && latest && agentLiveProgress(data);
  const failure = last && task.done && task.error;
  if (live?.busy) {
    const running = task.step_log.filter(step => step.status === 'running' && step.tool !== '模型请求');
    if (running.length > 1) {
      for (const step of running) history.appendChild(agentActivityRow({at:step.started_at,
        label:`正在调用「${agentTraceTool(task, step.tool)}」`, title:step.tool}));
    }
  }
  const recent = items.at(-1);
  let caption = '';
  let error = false;
  if (failure) {
    caption = `${task.status_label} · ${agentFailureLabel(task)}`;
    error = task.status !== 'cancelled';
  } else if (!live) {
    if (last && (data.delivery?.report_status || data.review)) {
      const phase = data.delivery?.report_status;
      const text = phase === 'accepted' ? '文字已受理' : agentDeliveryLabels[phase];
      caption = [agentReviewLabels[data.review], text, agentAttachmentSummary(data.delivery)].filter(Boolean).join(' · ');
      error = ['failed','blocked'].includes(phase) || ['invalid','reject'].includes(data.review) ||
        ['not_sent','unconfirmed','partial'].includes(data.delivery?.attachment_status);
    }
    if (!caption && recent) {
      const end = recent.transitions?.at(-1) || recent;
      caption = !last && recent.kind === 'task' && end.status === 'running' ? '已开始执行' : end.label;
      error = ['failed','timeout','interrupted','blocked'].includes(end.status);
    }
    if (!caption && last) caption = task.status_label;
    if (!caption && first) caption = agentExecutorNames[task.executor_id] || '委托信息';
  }
  if (!caption && !live) return null;
  const fold = el(history.childElementCount ? 'details' : 'div', 'agent-activity-fold');
  fold.dataset.key = `${task.id}-activity-${msg.seq ?? 'empty'}`;
  const head = el(history.childElementCount ? 'summary' : 'div', 'agent-activity-head');
  if (msg.kind === 'prompt' && (last || items.some(item => item.title))) {
    fold.classList.add('is-executor');
    head.appendChild(el('span', 'agent-activity-actor', agentExecutorNames[task.executor_id] || 'Agent'));
  }
  if (caption) head.appendChild(el('span', `agent-activity-caption${error ? ' is-error' : ''}`, caption));
  if (last && latest) head.appendChild(el('small', 'agent-live-progress'));
  fold.appendChild(head);
  if (history.childElementCount) {
    history.setAttribute('aria-label', '执行历史');
    fold.appendChild(history);
  }
  return fold;
}

function agentRound(route, data, latest) {
  const {task} = data;
  const round = el('section', 'agent-trace-messages');
  const heading = [`第 ${task.round} 轮`, task.status_label, task.continued && '已续接原会话',
    task.done && task.duration_ms > 0 && agentDurationText(task.duration_ms)].filter(Boolean).join(' · ');
  round.appendChild(el('div', 'agent-milestone', heading));
  const log = el('div', 'agent-trace-message-page');
  if (data.next) {
    const older = agentTraceButton('加载更早的对话', async () => {
      if (route.loading) return;
      route.loading = older.disabled = true;
      try {
        const res = await route.get(task.id, data.next);
        if (route !== agentTraceRoute || $('status-session').value !== route.scope) return;
        data.text.push(...res.text);
        data.next = res.next;
        route.render(true);
      } catch (error) { if (route === agentTraceRoute) toast(error.message); }
      finally { route.loading = older.disabled = false; }
    });
    log.appendChild(older);
  }
  // 未产生正文或正文已清除时，仍保留真实的运行记录，不伪造发言。
  const messages = data.text.length ? [...data.text].reverse() : [{at:0}];
  const groups = agentMessageActivity(data, messages, latest);
  const outputs = new Map();
  for (const file of data.artifacts || []) {
    let at = messages.findLastIndex(m=>m.kind==='assistant' && m.at<=file.created_at);
    if (at<0 || messages.slice(at+1).some(m=>m.kind==='prompt' && m.at<=file.created_at)) {
      at = messages.findIndex(m=>m.kind==='assistant' && m.at>=file.created_at);
    }
    if (at<0 || (data.next && file.created_at<messages[0].at)) continue;
    if (!outputs.has(at)) outputs.set(at,[]);
    outputs.get(at).push(file);
  }
  messages.forEach((msg, i) => {
    const turn = el('div', `agent-turn${msg.kind === 'prompt' ? ' is-prompt' : ''}`);
    if (msg.kind) turn.appendChild(agentBubble(msg, task, route, msg.kind==='prompt' ? msg.attachments : outputs.get(i)));
    else if (task.done) turn.appendChild(el('small', 'muted', '本轮暂无可见正文'));
    const activity = agentActivityFold(data, msg, groups[i], {
      first:!i && !data.next, last:i === messages.length - 1, latest,
    });
    if (activity) turn.appendChild(activity);
    log.appendChild(turn);
  });
  round.appendChild(log);
  return round;
}

function openAgentTrace(item, trigger) {
  const host = $('agent-task-detail');
  const scope = $('status-session')?.value;
  if (!host || !scope) return;
  const route = {scope, session:item.session, trigger, root:item.chain_root || item.id};
  clearTimeout(agentTraceRoute?.clock);
  agentTraceRoute = route;
  $('agent-work').classList.add('hidden'); host.classList.remove('hidden');
  const bar = el('div', 'agent-trace-toolbar');
  const back = agentTraceButton('← 返回工作中心', () => closeAgentTrace());
  const refresh = agentTraceButton('刷新记录', () => route.refresh(false));
  const status = el('span','muted','读取中…');
  bar.append(back, refresh, status);
  const grid = el('div', 'agent-chat-grid');
  const feed = el('article', 'card agent-feed');
  grid.appendChild(feed); host.replaceChildren(bar, grid); back.focus();
  route.get = async (id, before = 0, chain = 0) => {
    const data = await apiGet('agent/tasks/detail', {scope, session:item.session, task_id:id, before, chain});
    if (!data?.ok) throw new Error(data?.reason || '读取失败');
    return data;
  };
  route.rounds = [];
  route.render = (paging = false) => {
    const last = route.rounds.at(-1);
    // 翻页不重设时钟，避免用旧响应的 server_time 校准导致计时倒退。
    const live = paging && feed.querySelector('.agent-live-progress');
    const opened = new Map();
    for (const node of feed.querySelectorAll('details[open][data-key]')) {
      const list = node.querySelector(':scope > .agent-activity-list');
      const reading = list && list.scrollHeight - list.clientHeight - list.scrollTop > 2;
      opened.set(node.dataset.key, reading ? list.scrollTop : null);
    }
    feed.replaceChildren(el('h3', '', route.rounds[0].task.goal), ...route.rounds.map(d => agentRound(route, d, d === last)));
    for (const node of feed.querySelectorAll('details[data-key]')) {
      // 首次展开定位到最新步骤。刷新时只跟随原本已在底部的列表。
      if (node.classList.contains('agent-activity-fold')) {
        const offset = opened.get(node.dataset.key);
        node.addEventListener('toggle', () => {
          if (!node.open || !node.isConnected) return;
          const list = node.querySelector('.agent-activity-list');
          list.scrollTop = offset ?? list.scrollHeight;
        }, {once:true});
      }
      node.open = opened.has(node.dataset.key);
    }
    if (live) feed.querySelector('.agent-live-progress').replaceWith(live);
    else updateAgentProgress(feed, last);
  };
  route.refresh = async auto => {
    if (route.loading) return;
    route.loading = refresh.disabled = true;
    try {
      const data = await route.get(item.id, 0, 1);
      const ids = data.chain?.length ? data.chain : [item.id];
      const rounds = [];
      for (const id of ids) {
        if (route !== agentTraceRoute) return;
        rounds.push(id === item.id ? data : await route.get(id));
      }
      if (route !== agentTraceRoute || $('status-session').value !== scope) return;
      if (!auto) grid.querySelector('aside')?.remove();
      if (!grid.querySelector('aside')) grid.prepend(agentHistory(route, data.recent || []));
      const last = rounds.at(-1);
      const age = Date.now() / 1000 - last.task.finished_at;
      const pending = agentPendingDelivery.has(last.delivery?.report_status);
      route.live = !last.task.done || pending || (age < 300 && (!last.review || last.review === 'delegated'));
      status.textContent = [`${rounds.length} 轮`, agentReviewLabels[last.review] || last.task.status_label,
        agentAttachmentSummary(last.delivery), route.live ? '自动刷新' : ''].filter(Boolean).join(' · ');
      const signature = JSON.stringify(rounds.map(d => [d.task.id,agentPersona(d.task),d.task.status,d.task.error,d.review,d.quality,d.delivery,
        d.text[0]?.seq,d.text.at(-1)?.seq,d.next,d.history.at(-1)?.seq,d.task.step_log,d.artifacts,d.text.map(m=>m.attachments)]));
      // 仅保留同任务且与新首页有交集的连续正文。清空、过期或跳页后不拼接旧记录。
      if (auto && signature === route.signature) return updateAgentProgress(feed, last);
      for (const current of rounds) {
        if (!current.next) continue;
        const prior = route.rounds.find(d => d.task.id === current.task.id);
        const overlap = prior?.text.findIndex(m => m.seq === current.next) ?? -1;
        if (overlap < 0) continue;
        current.text.push(...prior.text.slice(overlap + 1));
        current.next = prior.next;
        if (current.text.length >= 200) { current.text.length = 200; current.next = 0; }
      }
      route.rounds = rounds;
      route.render();
      route.signature = signature;
    } catch (error) {
      if (agentTraceRoute !== route) return;
      clearTimeout(route.clock);
      status.textContent = error.message || '读取失败';
      const line = feed.querySelector('.agent-live-progress:not([hidden])');
      if (line) {
        line.classList.remove('is-busy');
        line.title = '';
        line.textContent = '进度更新失败，等待重试';
      }
    } finally {route.loading = refresh.disabled = false;}
  };
  route.refresh(false);
}

function agentTraceTime(stamp) {
  return Number(stamp) > 0 ? new Date(Number(stamp) * 1000).toLocaleString() : '';
}

const agentPermissionNames = {'read-only':'只读', 'workspace-write':'标准工作区（推荐）', 'danger-full-access':'完全访问'};


let agentExecutorRequest = 0;
function agentEffortSlider(name, onChange) {
  const names = {off:"关闭", none:"无", minimal:"最低", low:"低", medium:"中", high:"高", xhigh:"极高", max:"最高", ultra:"超高"};
  const root = el("div", "agent-effort");
  const head = el("div", "agent-effort-head");
  const readout = el("span", "agent-effort-value");
  const meter = el("span", "agent-effort-meter");
  meter.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 5; i++) meter.append(el("i"));
  head.append(el("span", "", "推理强度"), meter, readout);
  const scale = el("div", "agent-effort-scale");
  const rail = el("div", "agent-effort-rail");
  rail.setAttribute("aria-hidden", "true");
  const ticks = el("div", "agent-effort-ticks");
  const knob = el("span", "agent-effort-knob");
  const fill = el("div", "agent-effort-fill");
  const glint = el("i");
  const flow = el("span", "agent-effort-flow");
  fill.append(flow, glint);
  rail.append(fill, ticks, knob);
  const input = el("input", "");
  input.type = "range";
  input.min = "0";
  input.step = "1";
  input.setAttribute("aria-label", `${name}推理强度`);
  scale.append(rail, input);
  const hint = el("span", "muted", "此模型未声明可选档位。");
  root.append(head, scale, hint);
  let values = [];
  const selected = () => values[input.valueAsNumber] || "";
  function paint() {
    const index = input.valueAsNumber;
    const ratio = index / Math.max(values.length - 1, 1);
    const key = selected();
    const label = names[key] ? `${names[key]} · ${key}` : key || "客户端默认";
    input.setAttribute("aria-valuetext", label);
    readout.textContent = label;
    const pos = `calc(12px + (100% - 24px) * ${ratio})`;
    root.style.setProperty("--effort-pos", pos);
    root.style.setProperty("--effort-hue", String(215 + Math.round(ratio * 49)));
    const power = !key || key === "off" || key === "none" ? 0 : ratio;
    flow.hidden = !power;
    flow.style.setProperty("--flow-period", `${2600 - 2080 * power}ms`);
    flow.style.setProperty("--flow-power", String(power));
    const bars = Math.ceil(power * 5);
    Array.from(meter.children).forEach((bar, i) => bar.classList.toggle("lit", i < bars));
    Array.from(ticks.children).forEach((tick, i) => {
      tick.classList.toggle("selected", i === index);
      tick.classList.toggle("passed", i < index);
    });
  }
  input.oninput = () => {
    paint();
    onChange();
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches && knob.animate) {
      glint.animate([{transform:"translateX(-110%)"}, {transform:"translateX(310%)"}],
        {duration:460, easing:"ease-out"});
      knob.animate([{scale:"0.85"}, {scale:"1.18", offset:0.42}, {scale:"1"}], {duration:260, easing:"ease-out"});
    }
  };
  function reset(levels, preferred) {
    // The slider index is presentation only. The API always receives the model's actual effort ID.
    values = ["", ...levels];
    root.hidden = !levels.length;
    input.disabled = scale.hidden = !levels.length;
    hint.hidden = true;
    input.max = String(levels.length || 1);
    input.value = String(Math.max(0, values.indexOf(preferred)));
    ticks.replaceChildren();
    values.forEach((key, i) => {
      const tick = el("span", "", key ? names[key] || String(i) : "默认");
      tick.style.left = `calc(12px + (100% - 24px) * ${i / (levels.length || 1)})`;
      ticks.append(tick);
    });
    paint();
  }
  return { root, reset, get value() { return selected(); } };
}

function localExecutorFields(card, item, data, status) {
  const info = data.local?.[item.id] || {};
  const saved = data.models?.[item.id] || {};
  let catalog = info.catalog || {};
  let detected = saved.cli_path ? "" : info.path || "";
  const manual = el("input", "");
  manual.value = saved.cli_path || "";
  manual.autocomplete = "off";
  manual.spellcheck = false;
  manual.placeholder = "留空时自动搜索";
  manual.setAttribute("aria-label", `${item.name} CLI 路径`);
  const path = el("code", "agent-path");
  const details = el("details", "agent-cli-manual");
  details.append(el("summary", "", "CLI 路径"));
  const model = el("select", "");
  model.setAttribute("aria-label", `${item.name}执行模型`);
  const custom = el("input", "");
  custom.setAttribute("aria-label", `${item.name}自定义模型`);
  custom.placeholder = item.id === "dsh" ? "provider/model 或模型 ID" : "模型 ID";
  const effort = agentEffortSlider(item.name, changed);
  const modelId = () => model.value === "@custom" ? custom.value.trim() : model.value;
  const fields = () => {
    if (model.value === "@custom" && !modelId()) throw Error(`请填写 ${item.name} 模型 ID 或选择客户端默认。`);
    return { model: modelId(), reasoning_effort: effort.value, cli_path: manual.value.trim() };
  };
  function updateEfforts(preferred = "") {
    custom.hidden = model.value !== "@custom";
    let id = model.value === "@custom" ? modelId() : model.value || catalog.default;
    if (item.id === "dsh" && id && !id.includes("/") && catalog.default?.includes("/"))
      id = `${catalog.default.split("/")[0]}/${id}`;
    const levels = catalog.choices?.find(row => row.id === id)?.efforts || [];
    effort.reset(levels, preferred);
  }
  function populate(id, preferred) {
    model.replaceChildren(new Option(catalog.default ? `客户端默认 · ${catalog.default}` : "客户端默认", ""));
    for (const row of catalog.choices || []) model.add(new Option(row.id, row.id));
    model.add(new Option("手动输入模型…", "@custom"));
    model.value = id && !catalog.choices?.some(row => row.id === id) ? "@custom" : id;
    if (model.value === "@custom") custom.value = id;
    updateEfforts(preferred);
  }
  populate(saved.provider && item.id === "dsh" ? `${saved.provider}/${saved.model}` : saved.model || "", saved.reasoning_effort);
  const feedback = el("p", "muted agent-executor-feedback");
  feedback.setAttribute("aria-live", "polite");
  function show(label, tone, message) {
    status.textContent = label;
    status.className = `agent-status-pill ${tone}`;
    feedback.textContent = message;
  }
  let revision = 0;
  function changed() {
    ++revision;
    markDirty("executors");
    path.textContent = manual.value.trim() || detected || "保存时自动搜索";
    show("待测试", "muted", "设置已更改。测试使用当前选择，保存后用于新任务。");
  }
  manual.oninput = changed;
  model.onchange = custom.oninput = () => { updateEfforts(); changed(); };
  path.textContent = manual.value.trim() || detected || "未检测到 CLI";
  feedback.textContent = !item.detected ? "请自动搜索或指定 CLI 路径。" : item.enabled
    ? "连接状态尚未验证。" : "本机 CLI 已检测到，但当前未列入可用执行器。";
  async function check(search) {
    const current = ++revision;
    probe.disabled = scan.disabled = true;
    show(search ? "搜索中" : "测试中", "muted", search ? "正在检查本机安装位置…" : "正在验证模型响应…");
    try {
      const request = search ? {id:item.id, action:"discover"} : {id:item.id, options:fields()};
      const res = await apiPost("agent/executors/test", request);
      if (current !== revision) return;
      if (!res?.ok) {
        if (search) { details.open = true; detected = ""; path.textContent = manual.value.trim() || "未检测到 CLI"; }
        show(search ? "搜索失败" : "连接失败", "warn", res?.reason || "检测失败。");
      } else if (search) {
        const id = modelId();
        catalog = res.catalog || catalog;
        const previousEffort = effort.value;
        populate(id, previousEffort);
        if (manual.value || previousEffort !== effort.value) markDirty("executors");
        manual.value = "";
        path.textContent = detected = res.path;
        show("待测试", "muted", `已识别 CLI v${res.version}。保存后自动跟随安装路径，尚未测试模型。`);
      } else {
        const latency = Number.isFinite(res.latency_ms) ? ` · ${(res.latency_ms / 1000).toFixed(1)} 秒` : "";
        const workspace = res.workspace_backend;
        if (workspace === "unverified") {
          show("工作区未验证", "warn", `模型已连接 · v${res.version}${latency}。未通过 Windows 沙箱读写检查，原生文件操作可能受限。`);
        } else {
          const detail = workspace ? ` · 工作区读写正常${workspace === "mxc" ? "（MXC）" : ""}` : "";
          show("连接正常", "ok", `模型响应有效 · v${res.version}${latency}${detail}`);
        }
      }
    } catch (error) {
      if (current === revision) show("检测失败", "warn", String(error.message || error));
    } finally { probe.disabled = scan.disabled = false; }
  }
  const scan = agentTraceButton("自动搜索", () => check(true));
  const probe = agentTraceButton(item.id === "codex" ? "测试执行器" : "测试模型连接", () => check(false));
  probe.title = "测试会发送简短请求，可能产生少量用量";
  const row = el("div", "agent-executor-card-head");
  row.append(el("span", "muted", "当前路径"), scan);
  details.append(row, path, agentField("手动指定路径", manual), el("small", "muted", info.hint || ""));
  const settings = el("div", "agent-cli-options");
  settings.append(agentField("执行模型", model), custom, effort.root);
  const connect = el("div", "agent-executor-footer");
  connect.append(probe, feedback);
  card.append(settings, details, connect);
  return fields;
}

async function loadAgentExecutors() {
  const host = $("agent-executor-settings");
  if (!host) return;
  // 切回执行器页时保留未提交的表单，只同步与全局设置共用的字段。
  if (ui.dirtyDomains.has("executors") && ui.agent.executorForm) {
    ui.agent.executorForm.syncWorld();
    return;
  }
  ui.agent.executorForm = null;
  const generation = ++agentExecutorRequest;
  host.replaceChildren(el("p", "muted", "正在读取执行器设置…"));
  try {
    const data = await apiGet("agent/executors");
    if (generation !== agentExecutorRequest) return;
    if (!data?.ok) throw new Error(data?.reason || "无法读取执行器设置。");
    renderAgentExecutors(host, data);
  } catch (error) {
    if (generation === agentExecutorRequest) host.replaceChildren(el("p", "alert", String(error.message || error)),
      agentTraceButton("重试", loadAgentExecutors));
  }
}

const CLI_INSTALL_TARGETS = [
  {
    id: "codex",
    name: "Codex",
    summary: "仅需 CLI；若已装 Codex 桌面端（官网下载版或微软商店版），可直接定位内置 codex.exe",
    envVar: "SOLIS_CODEX_CLI",
  },
  {
    id: "dsh",
    name: "DeepSeek Harness (dsh)",
    summary: "需安装桌面端，桌面端自带 dsh CLI（勿用 npm 安装）",
    envVar: "SOLIS_DSH_CLI",
  },
  {
    id: "agy",
    name: "Antigravity",
    summary: "官方独立 CLI 二进制（agy），安装后需完成 Google OAuth 登录",
    envVar: "SOLIS_AGY_CLI",
  },
];

function detectClientOs() {
  const hint = `${navigator.userAgentData?.platform || ""} ${navigator.platform || ""} ${navigator.userAgent || ""}`.toLowerCase();
  if (hint.includes("mac") || hint.includes("darwin")) return "macOS";
  if (hint.includes("linux") || hint.includes("x11")) return "Linux";
  return "Windows";
}

function buildCliInstallPrompt(selectedIds, osName = "Windows") {
  const picked = CLI_INSTALL_TARGETS.filter(item => selectedIds.includes(item.id));
  if (!picked.length) return "请至少勾选一个需要安装或定位的 CLI 执行器。";
  const isWin = osName === "Windows";
  const isMac = osName === "macOS";
  const sections = [];
  if (picked.some(item => item.id === "codex")) {
    sections.push(isWin
      ? `### Codex (\`codex\`)\n- **优先探测是否已有桌面端或现有 CLI（不要重复安装）**：\n  1. 先查 ` + "`where.exe codex`" + `。\n  2. 再查 **Codex 桌面端**（包括 **官网安装包版** 与 **微软商店版**）：\n     - 官网下载安装包版常见内置路径：` + "`%LOCALAPPDATA%\\Programs\\Codex\\resources\\codex.exe`" + `、` + "`%ProgramFiles%\\Codex\\resources\\codex.exe`" + `（或自定义安装目录下的 ` + "`resources\\codex.exe`" + `）；**注意不要误选外层桌面 GUI 程序 ` + "`Codex.exe`" + `**。\n     - 微软商店版桌面端：` + "`(Get-AppxPackage -Name OpenAI.Codex).InstallLocation`" + ` 下的 ` + "`app\\resources\\codex.exe`" + `。\n  3. 再查 npm 包内置二进制 ` + "`%APPDATA%\\npm\\node_modules\\@openai\\codex*\\vendor\\*-pc-windows-msvc\\codex\\codex.exe`" + `。\n  4. 只要以上任一途径已存在可用的真实 ` + "`codex.exe`" + `，**不要再重新装一遍 CLI**，直接记下它的完整路径即可。\n  5. 若本机确实未安装桌面端也无 CLI，再确认本机已有 Node.js/npm 后安装官方 CLI（` + "`npm install -g @openai/codex`" + `），并找到真实 ` + "`codex.exe`" + ` 路径（SOLIS 在 Windows 上不接受 ` + "`codex.cmd`" + `）。\n- **登录确认**：运行 ` + "`codex login status`" + `（或 ` + "`codex --version`" + `）；若尚未登录，暂停并引导我完成登录。`
      : `### Codex (\`codex\`)\n- **优先探测**：先查 ` + "`which codex`" + `、常见安装目录（` + "`/usr/local/bin`" + `、` + "`/opt/homebrew/bin`" + `、` + "`~/.local/bin`" + `）${isMac ? "及 `/Applications/Codex.app` 内置 CLI" : ""}；若已存在则直接使用。\n- **未安装时**：确认 Node.js/npm 可用后执行 ` + "`npm install -g @openai/codex`" + `。\n- **登录确认**：检查登录态；若需浏览器或 API Key 登录，请暂停并引导我完成。`);
  }
  if (picked.some(item => item.id === "dsh")) {
    sections.push(isWin
      ? `### DeepSeek Harness (\`dsh\`)\n- **关键规则**：\`dsh\` CLI **随 DeepSeek Harness 桌面端自带**，**严禁执行 \`npm install -g dsh\` 或第三方包**。\n- **优先探测**：检查 ` + "`where.exe dsh`" + ` 与默认安装路径 ` + "`%LOCALAPPDATA%\\Programs\\DeepSeek Harness\\resources\\runtime\\cli\\bin\\dsh.cmd`" + `。\n- **未安装桌面端时**：停下来把 DeepSeek Harness 官方下载安装步骤发给我；等我下载安装并登录桌面端后再继续。\n- **验收路径**：确认可用后给出 ` + "`dsh.cmd`" + `（或 ` + "`dsh.exe`" + `）完整路径，不要填写外层的 ` + "`DeepSeek Harness.exe`" + `。`
      : `### DeepSeek Harness (\`dsh\`)\n- **关键规则**：\`dsh\` CLI **随 DeepSeek Harness 桌面端自带**，**严禁执行 \`npm install -g dsh\`**。\n- **优先探测**：检查 ` + "`which dsh`" + ` 与 ${isMac ? "`/Applications/DeepSeek Harness.app` 内置 CLI 路径" : "常见安装路径中的 `dsh` 可执行文件"}。\n- **未安装桌面端时**：暂停并引导我先安装、登录 DeepSeek Harness 桌面端，再继续验收。`);
  }
  if (picked.some(item => item.id === "agy")) {
    sections.push(isWin
      ? `### Antigravity CLI (\`agy\`)\n- **优先探测**：先检查 ` + "`where.exe agy`" + ` 与默认路径 ` + "`%LOCALAPPDATA%\\agy\\bin\\agy.exe`" + `；若已存在且可执行则直接复用。\n- **未安装时**：运行官方安装脚本 ` + "`irm https://antigravity.google/cli/install.ps1 | iex`" + `。\n  - 如果 PowerShell 下载大文件超时或连接重置，改为从 ` + "`https://antigravity.google/cli/install.cmd`" + ` 安装，或用原生 ` + "`curl.exe -fSL --http1.1 -C - --retry 10`" + ` 断点续传到 staging 目录并按官方 manifest 校验 SHA512 后执行 ` + "`agy.exe install`" + `。\n- **登录确认**：用 ` + "`agy usage`" + ` / ` + "`agy models`" + `（非交互）检查是否已自动复用桌面端登录；若未登录，暂停并提示我在终端运行 ` + "`agy login`" + ` 完成 Google 登录。`
      : `### Antigravity CLI (\`agy\`)\n- **优先探测**：先检查 ` + "`which agy`" + ` 与 ` + "`~/.local/bin/agy`" + `。\n- **未安装时**：执行官方脚本 ` + "`curl -fsSL https://antigravity.google/cli/install.sh | bash`" + `。\n- **登录确认**：运行 ` + "`agy usage`" + ` 或 ` + "`agy models`" + ` 验证登录态；若未登录，暂停并引导我执行 ` + "`agy login`" + `。`);
  }
  const envList = picked.map(item => `${item.name}: ${item.envVar}`).join(" / ");
  return [
    `请帮我在当前电脑（宿主机系统：${osName}）探测、安装并配置以下 CLI 执行器，以便接入 AstrBot SOLIS 后台 Agent：${picked.map(item => item.name).join("、")}。`,
    "",
    "请严格遵守以下原则：",
    "1. **先探测、不盲装**：先检查是否已存在 CLI 或对应桌面端内置 CLI，确认可用则直接复用。",
    "2. **需人工操作时主动暂停**：遇到需要我手动下载安装桌面端或浏览器 OAuth 登录的步骤时，明确停下来告诉我怎么操作，等我回复“好了”再继续验收。",
    "3. **不要破坏现有环境**：不要随意修改全局 nvm/Python 默认版本，也不要安装未请求的工具。",
    "",
    ...sections,
    "",
    "### 最终验收与交付格式",
    "全部完成后，请逐一运行 `--version`（或只读状态命令）验证成功，并按下面格式整理结果给我：",
    "- **可执行文件路径**（可直接复制到 SOLIS 执行器设置的「手动指定路径」，若已在系统 PATH 自动识别也请写明实际路径）",
    `- **对应环境变量名**（如走环境变量覆盖时使用：${envList}）`,
    "- **版本与登录状态**（如有需要重启 AstrBot 才能刷新 PATH 的情况请一并提醒）",
  ].join("\n");
}

function openCliInstallPromptDialog(data) {
  const statusMap = new Map((data?.items || []).map(item => [item.id, item]));
  const undetected = CLI_INSTALL_TARGETS.filter(t => statusMap.has(t.id) && !statusMap.get(t.id)?.detected).map(t => t.id);
  const selected = new Set(undetected.length ? undetected : ["codex"]);
  let currentOs = detectClientOs();

  const dialog = el("dialog", "agent-install-dialog");
  const head = el("div", "agent-executor-card-head");
  const closeTop = agentTraceButton("关闭", () => dialog.close());
  head.append(el("h3", "", "生成 CLI 一键安装提示词"), closeTop);
  const intro = el("p", "muted", "勾选需要安装的执行器，复制提示词发给你常用的编码 Agent（如 Codex、AGY、Cursor、Claude Code 等）按步骤检测并安装，再回这里点「自动搜索」和「测试模型连接」。");

  const osSelect = agentSelect("宿主机系统", { Windows: "Windows", macOS: "macOS", Linux: "Linux" }, currentOs);
  const checks = el("div", "agent-install-targets");
  const preview = el("textarea", "agent-install-preview");
  preview.readOnly = true;
  preview.rows = 14;
  preview.setAttribute("aria-label", "CLI 安装提示词预览");

  const sync = () => {
    preview.value = buildCliInstallPrompt([...selected], osSelect.value);
  };
  osSelect.onchange = sync;

  for (const target of CLI_INSTALL_TARGETS) {
    const row = el("label", "agent-install-option");
    const box = el("input", "");
    box.type = "checkbox";
    box.checked = selected.has(target.id);
    box.onchange = () => {
      if (box.checked) selected.add(target.id);
      else selected.delete(target.id);
      sync();
    };
    const avatar = el("span", "agent-avatar");
    fillExecutorAvatar(avatar, target.id, target.name);
    const meta = el("span", "agent-install-option-meta");
    const info = statusMap.get(target.id);
    const badgeText = !info ? "独立工具" : info.detected ? "本机已检测到" : "未检测到";
    const titleLine = el("span", "agent-install-option-title");
    titleLine.append(el("strong", "", target.name), el("span", `agent-status-pill ${info?.detected ? "ok" : "muted"}`, badgeText));
    meta.append(titleLine, el("small", "muted", target.summary));
    row.append(box, avatar, meta);
    checks.appendChild(row);
  }
  sync();

  const copyBtn = agentTraceButton("复制提示词", async () => {
    await copyPlainText(preview.value, "安装提示词已复制");
    copyBtn.textContent = "已复制";
    setTimeout(() => { if (copyBtn.isConnected) copyBtn.textContent = "复制提示词"; }, 1800);
  }, "primary small");
  const selectAllBtn = agentTraceButton("全选", () => {
    checks.querySelectorAll('input[type="checkbox"]').forEach((box, idx) => {
      box.checked = true;
      selected.add(CLI_INSTALL_TARGETS[idx].id);
    });
    sync();
  });
  const footer = el("div", "agent-install-actions");
  footer.append(selectAllBtn, agentTraceButton("关闭", () => dialog.close()), copyBtn);

  dialog.append(head, intro, agentField("当前宿主机系统", osSelect), checks, agentField("生成的提示词（可直接发给任意本地 Agent）", preview), footer);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  document.body.appendChild(dialog);
  dialog.showModal();
}

function renderAgentExecutors(host, data) {
  if (!data.local) {
    host.replaceChildren(el("p", "alert", "执行器设置已更新，请重载插件后刷新页面。"));
    return;
  }
  const hero = el("div", "agent-trace-hero");
  const heroHead = el("div", "agent-trace-hero-head");
  const heroTitle = el("div", "");
  heroTitle.append(el("div", "agent-trace-kicker", "SOLIS / 执行设置"), el("h2", "", "执行器设置"));
  const installBtn = agentTraceButton("一键生成 CLI 安装提示词", () => openCliInstallPromptDialog(data));
  heroHead.append(heroTitle, installBtn);
  hero.append(heroHead);
  const cards = el("div", "agent-executor-cards");
  const enabled = new Map();
  const modelSettings = new Map();
  let astrbotProviderSelect = null;
  const select = el("select", "");
  select.setAttribute("aria-label", "默认执行器");

  for (const item of data.items) {
    const card = el("article", "card agent-trace-card agent-executor-card");
    const isHost = item.id === "astrbot";
    const control = el("div", "agent-executor-card-head");
    const titleWrap = el("div", "agent-executor-title");
    const avatar = el("span", "agent-avatar agent-executor-avatar");
    fillExecutorAvatar(avatar, item.id, item.name);
    titleWrap.append(avatar, el("h3", "", item.name));
    control.append(titleWrap);
    const probeLabel = isHost ? (item.available ? "内置可用" : "不可用") :
      (!item.detected ? "未检测到" : (item.enabled ? "已启用" : "未启用"));
    const probeTone = isHost ? (item.available ? "ok" : "warn") :
      (!item.detected ? "warn" : (item.enabled ? "ok" : "muted"));
    const status = el("span", `agent-status-pill ${probeTone}`, probeLabel);
    const headActions = el("div", "agent-executor-head-actions");
    headActions.append(status);

    const option = el("option", "", item.name);
    option.value = item.id;
    option.disabled = !isHost && !item.enabled;
    select.appendChild(option);

    if (isHost) {
      control.append(headActions);
      card.append(control);
      const providerSel = el("select", "");
      providerSel.setAttribute("aria-label", "AstrBot 官方 Agent 模型供应商");
      providerSel.add(new Option("跟随主模型（默认）", ""));
      const currentPid = String(data.astrbot_provider_id || "").trim();
      const providers = Array.isArray(data.astrbot_providers) ? data.astrbot_providers : [];
      for (const p of providers) {
        if (p?.id) providerSel.add(new Option(p.label || p.id, p.id));
      }
      if (currentPid && !providers.some(p => p?.id === currentPid)) {
        providerSel.add(new Option(`${currentPid}（已保存）`, currentPid));
      }
      providerSel.value = currentPid;
      const hostFeedback = el("p", "muted agent-executor-feedback");
      const updateHostFeedback = () => {
        if (!providers.length) {
          hostFeedback.textContent = "未读取到供应商列表，请重载插件后刷新页面。";
        } else {
          hostFeedback.textContent = providerSel.value
            ? `将使用指定供应商：${providerSel.value}`
            : `留空时自动跟随插件主模型（已读取 ${providers.length} 个可用供应商）。`;
        }
      };
      updateHostFeedback();
      providerSel.onchange = () => { updateHostFeedback(); markDirty("executors"); };
      astrbotProviderSelect = providerSel;
      const hostOptions = el("div", "agent-cli-options");
      hostOptions.append(
        agentField("模型供应商", providerSel),
        el("p", "muted agent-host-desc", "内置官方执行器，直接复用 AstrBot 已配置的模型供应商与工具能力，无需额外安装 CLI。")
      );
      const hostFooter = el("div", "agent-executor-footer");
      hostFooter.append(hostFeedback);
      card.append(hostOptions, hostFooter);
    } else {
      const enabledInput = { value: !!item.enabled };
      const toggle = uiSwitchControl(item.enabled, (value) => {
        enabledInput.value = value;
        markDirty("executors");
        option.disabled = !value;
        if (!value && select.value === item.id) select.value = "astrbot";
        if (item.detected) {
          status.textContent = value ? "已启用" : "未启用";
          status.className = `agent-status-pill ${value ? "ok" : "muted"}`;
        }
      });
      toggle.title = "允许用于任务";
      enabled.set(item.id, enabledInput);
      headActions.append(toggle);
      control.append(headActions);
      card.append(control);
      modelSettings.set(item.id, localExecutorFields(card, item, data, status));
    }
    cards.appendChild(card);
  }

  select.value = enabled.get(data.default)?.value ? data.default : "astrbot";
  const world = ui.config.world;
  const agent = world.agent;
  const policy = data.policy;
  const prefs = el("article", "card agent-trace-card agent-policy-card");
  const prefsHead = el("div", "agent-policy-head");
  const prefsTitle = el("div", "agent-policy-title");
  prefsTitle.append(
    el("h3", "", "调度与权限策略"),
    el("p", "muted", "设置默认执行器、谁可以委托任务，以及本地执行器的文件系统权限。")
  );
  prefsHead.append(prefsTitle);

  const rowPrimary = el("div", "agent-policy-grid-2");
  const rowAccess = el("div", "agent-policy-grid-3");
  const owner = el("input", ""); owner.value = agent.owner_user_id || ""; owner.placeholder = "平台账号 ID";
  // 共享字段只写入世界配置，归属全局设置的「高级能力」。
  function editWorld(fields) {
    Object.assign(ui.config.world.agent, fields);
    markDirty("world", "advanced");
  }
  owner.oninput = () => {
    editWorld({owner_user_id:owner.value.trim()});
    // 主人变更后重新校验本地权限，完全访问需确认新的绑定。
    markDirty("executors");
  };
  const access = agentSelect("可委托对象", {owner:"仅主人",allow:"主人和白名单",deny:"黑名单以外的用户",all:"所有用户"}, policy.access);
  const approval = agentSelect("审批要求", {all:"所有任务均需审批",risky:"高风险任务需审批",off:"无需审批"}, ownerApprovalModeOf(world));
  function syncWorld() {
    const current = ui.config.world.agent;
    owner.value = current.owner_user_id || "";
    approval.value = ownerApprovalModeOf(ui.config.world);
  }
  approval.onchange = () => editWorld({owner_approval_mode:approval.value, owner_approval_enabled:approval.value !== "off"});
  owner.addEventListener("change", () => renderSettings());
  approval.addEventListener("change", () => renderSettings());
  const permission = agentSelect("本地执行权限", agentPermissionNames, policy.permission);
  const ids = el("textarea", ""); ids.rows = 2; ids.placeholder = "账号 ID 或 平台/ID，每行一个"; ids.value = policy.ids.join("\n");
  const list = el("div", "agent-policy-list");
  const contacts = agentSelect("添加通讯录成员", {"":"选择成员…"}, "");
  contacts.onchange = () => { if (contacts.value) ids.value += (ids.value ? "\n" : "") + contacts.value; contacts.value = ""; };
  const showList = async () => {
    list.hidden = !["allow", "deny"].includes(access.value);
    if (!list.hidden && contacts.options.length === 1) {
      try {
        const res = await apiGet("profile/people", { session: $("status-session")?.value || "" });
        for (const person of res.people || []) contacts.add(new Option(`${person.name || ""} · ${person.user_id}`, person.user_id));
      } catch { contacts.options[0].textContent = "通讯录暂不可用，可填写账号 ID"; }
    }
  };
  list.append(agentField("账号名单（主人始终允许）", ids), contacts,
    el("small", "muted", "仅填写账号 ID 时适用于所有平台；多平台账号可填写 平台/ID。"));
  access.onchange = showList;
  showList();
  rowPrimary.append(agentField("默认执行器", select), agentField("主人账号", owner));
  rowAccess.append(agentField("可委托对象", access), agentField("审批要求", approval), agentField("本地执行权限", permission));
  const routing = el("textarea", "");
  routing.value = data.routing_prompt || "";
  routing.rows = 3;
  routing.maxLength = 4000;
  routing.placeholder = "例如：代码实现优先使用 Codex；综合研究与网页/报告制作优先使用 Antigravity；资料整理和轻量脚本优先使用 DeepSeek Harness。这里只提供偏好，最终由她结合任务判断。";
  for (const control of [select, access, permission, contacts]) {
    control.addEventListener("change", () => markDirty("executors"));
  }
  ids.oninput = routing.oninput = () => markDirty("executors");
  const routingField = agentField("执行器分配提示", routing);
  routingField.append(el("small", "muted", "这是给她的语义参考，不是按关键词强制匹配；未填写时沿用默认执行器。"));
  const warning = el("p", "agent-policy-banner");
  const workspace = el("div", "agent-workspace-inline");
  workspace.append(
    el("span", "muted", "本地任务根目录"),
    el("code", "agent-path", data.workspace || "无法确定目录，请检查插件数据目录设置。")
  );
  const risk = "完全访问允许本地执行器以宿主账号权限在工作区外读写文件、运行命令，可能造成数据泄露或损失。仅主人任务可获得该权限，其他任务最高为标准工作区。";
  function updateRisk() {
    const full = permission.value === "danger-full-access";
    workspace.hidden = permission.value === "read-only";
    warning.className = full ? "alert agent-risk agent-policy-banner" : "muted agent-policy-banner";
    const grant = policy.full_scope;
    const bound = grant ? ` 当前授权范围：${grant.platform} / ${grant.owner}。` : "";
    warning.textContent = full ? risk + bound + " 保存时会绑定当前会话与主人账号。" :
      permission.value === "read-only" ? "只读权限：本地执行器仅返回结果，不写入任务文件。" :
        "标准工作区权限：每个任务在以任务编号命名的独立子目录中运行。";
  }
  permission.onchange = updateRisk;
  updateRisk();

  const result = el("p", "muted agent-policy-result", "");
  result.setAttribute("role", "status");
  ui.agent.executorForm = {
    syncWorld,
    async prepare(worldSnapshot) {
      const full = permission.value === "danger-full-access";
      const active = Array.from(enabled, ([id, state]) => state.value ? id : null).filter(Boolean);
      const confirm_session = $("status-session")?.value || "";
      const confirm_owner = String(worldSnapshot.agent.owner_user_id || "").trim();
      if ((active.length || access.value === "owner") && !confirm_owner) throw Error("请填写主人账号。");
      if (full && (!confirm_owner || !confirm_session.includes(":"))) throw Error("请先选择主人所在会话并填写主人账号。");
      const models = Object.fromEntries(Array.from(modelSettings, ([id, fields]) => [id, fields()]));
      const payload = { enabled: active, default: select.value,
        astrbot_provider_id: astrbotProviderSelect ? astrbotProviderSelect.value : "",
        confirm_full: full, confirm_session, confirm_owner,
        models, routing_prompt: routing.value.trim(),
        policy: { access: access.value, ids: ids.value.split(/[\s,，]+/).filter(Boolean), permission: permission.value } };
      if (payload.policy.ids.length > 500 || payload.policy.ids.some(id => Array.from(id).length > 128))
        throw Error("账号名单最多 500 项，每项不超过 128 个字符。");
      // 从任何页面保存，都要在首次写入前确认这份快照。
      if (full && !await confirmDialog({ title: "启用完全访问？", message: `${risk} 本次绑定：${confirm_session.split(":")[0]} / ${confirm_owner}。`, confirmText: "确认完全访问", danger: true })) return null;
      return payload;
    },
    apply(updated) {
      ++agentExecutorRequest;
      renderAgentExecutors(host, updated);
    },
  };
  const purge = agentTraceButton("清除历史提示词与回复", async () => {
    if (!await confirmDialog({ title: "清除执行记录", confirmText: "清除记录", danger: true,
      message: "将清除全部任务的提示词与回复，不影响任务状态或产物。" })) return;
    purge.disabled = true;
    try {
      const reply = await apiPost("agent/tasks/text/purge", { confirm: true });
      if (!reply?.ok) throw new Error(reply?.reason || "清除失败。");
      result.textContent = "执行记录已清除。";
    } catch (error) { result.textContent = String(error.message || error); }
    finally { purge.disabled = false; }
  });
  const maintenance = el("div", "agent-policy-footer");
  const maintenanceInfo = el("div", "agent-policy-footer-info");
  maintenanceInfo.append(
    workspace,
    el("small", "muted", "每轮实际提示词与可见回复自动保留 7 天（每任务最多 200 条），仅管理员可查看。"),
    result
  );
  maintenance.append(maintenanceInfo, purge);
  prefs.append(prefsHead, rowPrimary, rowAccess, list, warning, routingField, maintenance);
  host.replaceChildren(hero, cards, prefs);
}

