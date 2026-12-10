const $ = (selector) => document.querySelector(selector);
const editor = $('#editor');
const viewer = $('#viewer');
const confirmDelete = $('#confirm');
const status = $('#status');
const entryStatus = $('#entry-status');
const grid = $('#grid');
const more = $('#more');
let selectedFile;
let draftURL;
let editID;
let page = 1;
let query = '';
let requestID = 0;

async function api(url, options = {}) {
  if (options.method) options.headers = { ...options.headers, 'X-Monkey-Meme': '1' };
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error(options.method
      ? '連線中斷，寫入結果不明。請先重新搜尋確認。'
      : '無法連線，請確認本機服務已啟動。');
  }
  if (!response.ok) {
    if (options.method && response.status >= 500) {
      throw new Error('伺服器發生錯誤，寫入結果不明。請先重新搜尋確認。');
    }
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : '操作失敗，請確認輸入或重新整理。');
  }
  return response;
}

function button(text, handler) {
  const element = document.createElement('button');
  element.textContent = text;
  element.addEventListener('click', handler);
  return element;
}

function imageURL(item) { return '/api/memes/' + item.id + '/image'; }

function openViewer(item) {
  $('#viewer-title').textContent = item.title;
  $('#viewer-notes').textContent = item.notes;
  $('#full').src = imageURL(item);
  $('#full').alt = item.title;
  viewer.showModal();
}

async function pngFor(item) {
  const response = await api(imageURL(item));
  const bitmap = await createImageBitmap(await response.blob());
  try {
    const canvas = document.createElement('canvas');
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext('2d').drawImage(bitmap, 0, 0);
    return await new Promise((resolve, reject) => {
      canvas.toBlob((blob) => blob ? resolve(blob) : reject(new Error('PNG')), 'image/png');
    });
  } finally {
    bitmap.close();
  }
}

async function copy(item) {
  try {
    if (!navigator.clipboard?.write || !window.ClipboardItem) throw new Error('clipboard');
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': pngFor(item) })]);
    status.textContent = '已複製圖片。';
  } catch {
    status.textContent = '無法複製圖片。請使用該圖片的「下載」或「分享」。';
  }
}

function shareButton(item) {
  const share = button('分享', async () => {
    try {
      const files = [new File([await api(imageURL(item)).then((response) => response.blob())],
        'meme-' + item.id + '.webp', { type: 'image/webp' })];
      if (!navigator.canShare({ files })) throw new Error('share');
      await navigator.share({ files, title: item.title });
    } catch (error) {
      if (error.name !== 'AbortError') status.textContent = '無法分享這張圖片。請下載後分享。';
    }
  });
  return share;
}

function render(item) {
  const article = document.createElement('article');
  const preview = button('', () => openViewer(item));
  preview.className = 'preview';
  preview.setAttribute('aria-label', '放大預覽 ' + item.title);
  const thumb = document.createElement('img');
  thumb.src = imageURL(item) + '?thumb=true';
  thumb.alt = '';
  thumb.loading = 'lazy';
  preview.append(thumb);
  const title = document.createElement('h3');
  title.textContent = item.title;
  const tags = document.createElement('p');
  tags.className = 'tags';
  tags.textContent = item.tags.map((tag) => '#' + tag).join(' ');
  tags.hidden = !item.tags.length;
  const actions = document.createElement('div');
  actions.className = 'actions';
  const download = document.createElement('a');
  download.href = imageURL(item) + '?download=true';
  download.download = '';
  download.textContent = '下載';
  actions.append(button('複製', () => copy(item)), download);
  if (navigator.share && navigator.canShare) actions.append(shareButton(item));
  actions.append(button('編輯', () => openEditor(item)), button('刪除', () => askDelete(item)));
  article.append(preview, title, tags, actions);
  return article;
}

async function load(reset = true, message = '') {
  const id = ++requestID;
  const currentPage = reset ? 1 : page + 1;
  more.disabled = true;
  if (reset) {
    grid.replaceChildren();
    more.hidden = true;
    status.textContent = '載入中…';
  }
  try {
    const data = await api('/api/memes?' + new URLSearchParams({ q: query, page: currentPage }))
      .then((response) => response.json());
    if (id !== requestID) return;
    page = currentPage;
    $('#stats').textContent = '收藏 ' + data.stats.count + ' 張 · ' +
      new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 1 }).format(data.stats.bytes / 1000) + ' KB';
    grid.append(...data.items.map(render));
    more.hidden = !data.has_more;
    status.textContent = [message, grid.children.length ? '' : (query ? '找不到符合的梗圖。' : '還沒有收藏。')]
      .filter(Boolean).join(' ');
  } catch (error) {
    if (id === requestID) status.textContent = [message, error.message].filter(Boolean).join(' ');
  } finally {
    if (id === requestID) more.disabled = false;
  }
}

function clearDraft() {
  if (draftURL) URL.revokeObjectURL(draftURL);
  draftURL = undefined;
  selectedFile = undefined;
  $('#draft').removeAttribute('src');
  $('#draft').hidden = true;
}

function openEditor(item) {
  clearDraft();
  editID = item?.id;
  $('#entry').reset();
  $('#editor-title').textContent = item ? '編輯梗圖' : '新增梗圖';
  $('#drop').hidden = !!item;
  $('#title').value = item?.title ?? '';
  $('#tags').value = item?.tags.join(', ') ?? '';
  $('#notes').value = item?.notes ?? '';
  entryStatus.textContent = '';
  editor.showModal();
  if (item) {
    $('#draft').src = imageURL(item) + '?thumb=true';
    $('#draft').hidden = false;
  }
}

async function pasteImage() {
  try {
    if (!navigator.clipboard?.read) throw new Error('clipboard');
    const items = await navigator.clipboard.read();
    for (const item of items) {
      const format = item.types.find((type) => type.startsWith('image/'));
      if (format) {
        const image = await item.getType(format);
        if (editor.open && !editID && !$('#save').disabled) selectFile(image);
        return;
      }
    }
    entryStatus.textContent = '剪貼簿沒有圖片。請先複製圖片，或使用「選擇圖片」。';
  } catch {
    entryStatus.textContent = '無法讀取圖片剪貼簿。可在此頁直接貼上，或使用「選擇圖片」。';
  }
}

function selectFile(file) {
  clearDraft();
  if (file.size > 12 * 1024 * 1024) {
    entryStatus.textContent = '原始檔案不可超過 12 MiB。';
    return;
  }
  selectedFile = file;
  draftURL = URL.createObjectURL(file);
  $('#draft').src = draftURL;
  $('#draft').hidden = false;
  entryStatus.textContent = '';
}

$('#draft').addEventListener('error', () => {
  $('#draft').hidden = true;
  entryStatus.textContent = '瀏覽器無法預覽，伺服器會在儲存時驗證圖片。';
});

async function save(event) {
  event.preventDefault();
  const fields = {
    title: $('#title').value.trim(), notes: $('#notes').value,
    tags: $('#tags').value.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean),
  };
  if (!fields.title || fields.tags.length > 30 || fields.tags.some((tag) => tag.length > 60)) {
    entryStatus.textContent = '請輸入標題。最多 30 個標籤，每個不超過 60 字。';
    return;
  }
  if (!editID && !selectedFile) {
    entryStatus.textContent = '請先選擇、貼上或拖曳一張圖片。';
    return;
  }
  let options = { method: 'PATCH', body: JSON.stringify(fields), headers: { 'Content-Type': 'application/json' } };
  const editing = !!editID;
  if (!editing) {
    const body = new FormData();
    body.append('image', selectedFile);
    body.append('metadata', JSON.stringify(fields));
    options = { method: 'POST', body };
  }
  const controls = [...$('#entry').elements];
  controls.forEach((control) => { control.disabled = true; });
  entryStatus.textContent = '儲存中…';
  try {
    const item = await api('/api/memes' + (editing ? '/' + editID : ''), options)
      .then((response) => response.json());
    editor.close();
    if (!editing) {
      query = '';
      $('#query').value = '';
    }
    await load(true, item.over_target && !editing
      ? '已新增。為保留畫質，圖片超過 200 KB。'
      : (editing ? '已更新。' : '已新增。'));
  } catch (error) {
    entryStatus.textContent = error.message;
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
}

function askDelete(item) {
  $('#delete-message').textContent = '確定刪除「' + item.title + '」？';
  confirmDelete.returnValue = 'cancel';
  confirmDelete.addEventListener('close', async () => {
    if (confirmDelete.returnValue !== 'delete') return;
    try {
      await api('/api/memes/' + item.id, { method: 'DELETE' });
      await load(true, '已刪除。');
    } catch (error) {
      status.textContent = error.message;
    }
  }, { once: true });
  confirmDelete.showModal();
}

$('#add').addEventListener('click', () => openEditor());
$('#paste-image').addEventListener('click', pasteImage);
$('#close-editor').addEventListener('click', () => editor.close());
$('#close-viewer').addEventListener('click', () => viewer.close());
editor.addEventListener('cancel', (event) => {
  if ($('#save').disabled) event.preventDefault();
});
editor.addEventListener('close', clearDraft);
viewer.addEventListener('close', () => $('#full').removeAttribute('src'));
$('#entry').addEventListener('submit', save);
$('#search').addEventListener('submit', (event) => {
  event.preventDefault();
  query = $('#query').value.trim();
  load();
});
more.addEventListener('click', () => load(false));
$('#file').addEventListener('change', (event) => {
  if (event.target.files[0]) selectFile(event.target.files[0]);
  event.target.value = '';
});
const drop = $('#drop');
drop.addEventListener('dragover', (event) => {
  event.preventDefault();
  drop.classList.add('active');
});
drop.addEventListener('dragleave', () => drop.classList.remove('active'));
drop.addEventListener('drop', (event) => {
  event.preventDefault();
  drop.classList.remove('active');
  if (!$('#save').disabled && event.dataTransfer.files[0]) selectFile(event.dataTransfer.files[0]);
});
document.addEventListener('paste', (event) => {
  const file = [...(event.clipboardData?.files ?? [])].find((candidate) => candidate.type.startsWith('image/'));
  if (!file || viewer.open || confirmDelete.open || (editor.open && (editID || $('#save').disabled))) return;
  event.preventDefault();
  if (!editor.open) openEditor();
  selectFile(file);
});
load();
