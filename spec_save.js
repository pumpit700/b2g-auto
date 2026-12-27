// Prepare a local file first, then let a second user gesture open iOS sharing.
// The regular links remain available for large files and other formats.
(() => {
  const dialog = document.getElementById('specSave');
  const body = document.getElementById('specActions');
  const note = document.getElementById('specStatus');
  const limit = 6 * 1024 * 1024;
  let controller, objectUrl;

  function reset() {
    controller?.abort();
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
    body.replaceChildren();
    note.textContent = '';
  }
  dialog.addEventListener('close', reset);
  function button(label, click) {
    const el = document.createElement('button');
    el.type = 'button';
    el.textContent = label;
    el.onclick = click;
    body.append(el);
  }

  // Content-Disposition is often not exposed to browser JavaScript.
  // Never rename a web error response to a document.
  function extension(bytes) {
    const starts = (...values) => values.every((v,i)=>bytes[i]===v);
    if (starts(37,80,68,70,45)) return 'pdf';
    const text = new TextDecoder('latin1').decode(bytes);
    if (starts(80,75,3,4) && text.lastIndexOf('PK\x05\x06')>=0) {
      if (text.includes('Contents/section0.xml') || text.includes('application/hwp+zip')) return 'hwpx';
      if (text.includes('word/document.xml')) return 'docx';
      if (text.includes('xl/workbook.xml')) return 'xlsx';
      if (text.includes('ppt/presentation.xml')) return 'pptx';
      return 'zip';
    }
    if (starts(208,207,17,224,161,177,26,225)) {
      if (text.includes('HWP Document File')) return 'hwp';
      const names = text.replaceAll('\x00','');
      if (names.includes('WordDocument')) return 'doc';
      if (names.includes('Workbook')) return 'xls';
      if (names.includes('PowerPoint Document')) return 'ppt';
    }
    return '';
  }

  const large = '6MB를 넘는 파일은 기존 규격서 버튼으로 받아 주세요.';
  async function readFile(url, signal) {
    // Try the source without cookies. Where cross-origin reads are unavailable,
    // use the administrator's bound Apps Script for listed public files only.
    let response;
    try {
      response = await fetch(url, {credentials:'omit', redirect:'error', signal});
    } catch (e) {
      if (signal.aborted) throw e;
    }
    if (response?.status === 200) {
      if (Number(response.headers.get('content-length')) > limit) throw Error(large);
      const blob = await response.blob();
      if (blob.size > limit) throw Error(large);
      const bytes = new Uint8Array(await blob.arrayBuffer());
      const ext = extension(bytes);
      if (ext) return {bytes,ext};
    }
    if (!dashboardApi) throw Error('별도 저장 기능이 연결되지 않았습니다.');
    const result = await fetch(dashboardApi+'?spec='+encodeURIComponent(url),
      {credentials:'omit', cache:'no-store', signal});
    const data = await result.json();
    if (Array.isArray(data.records)) throw Error('관리자가 구글 시트의 별표 스크립트를 새 버전으로 배포해야 합니다.');
    if (data.error === 413) throw Error(large);
    if (data.error === 404) throw Error('현재 목록에서 파일을 찾지 못했습니다. 공고를 새로고침해 주세요.');
    if (!data.file || data.file.length > limit*4/3) throw Error('나라장터에서 파일을 받지 못했습니다.');
    const binary = atob(data.file);
    const bytes = new Uint8Array(binary.length);
    for (let i=0;i<binary.length;i++) bytes[i]=binary.charCodeAt(i);
    const ext = extension(bytes);
    if (!ext) throw Error('문서 형식을 확인할 수 없습니다. 기존 규격서 버튼을 이용해 주세요.');
    return {bytes,ext};
  }

  async function prepare(url) {
    reset();
    controller = new AbortController();
    const request = controller;
    const timeout = setTimeout(()=>request.abort(), 35000);
    note.textContent = '규격서를 준비하고 있습니다…';
    try {
      const {bytes,ext} = await readFile(url, request.signal);
      if (!dialog.open || request.signal.aborted) return;
      const params = new URL(url).searchParams;
      const id = params.get('bfSpecRegNo') || params.get('bidPbancNo');
      const name = [id,params.get('bidPbancOrd'),params.get('fileSeq')].filter(Boolean).join('-')+'.'+ext;
      const file = new File([bytes],name,{type:ext==='pdf'?'application/pdf':'application/octet-stream'});
      const share = {files:[file]};
      note.textContent = name;
      if (navigator.share && navigator.canShare?.(share)) {
        note.textContent += ' · 공유 메뉴에서 ‘파일에 저장’을 선택하세요.';
        button('공유 메뉴 열기', async () => {
          try { await navigator.share(share); }
          catch (e) {
            if (e.name !== 'AbortError') note.textContent = '공유가 지원되지 않습니다. 아래 다운로드 버튼을 눌러 주세요.';
          }
        });
      }
      const link = document.createElement('a');
      objectUrl = URL.createObjectURL(file);
      link.href = objectUrl;
      link.download = name;
      link.textContent = '짧은 이름으로 다운로드';
      body.append(link);
    } catch (error) {
      if (!dialog.open || controller !== request) return;
      note.textContent = request.signal.aborted ? '파일 준비 시간이 초과됐습니다.' :
        /[가-힣]/.test(error.message) ? error.message : '파일을 준비하지 못했습니다. 잠시 후 다시 시도해 주세요.';
      button('다시 시도', ()=>prepare(url));
    } finally { clearTimeout(timeout); }
  }
  document.addEventListener('click', event => {
    const trigger = event.target.closest('.spec-alternate');
    if (!trigger) return;
    const links = [...trigger.parentNode.querySelectorAll('a.dl-btn')];
    reset();
    dialog.showModal();
    if (links.length === 1) return prepare(links[0].href);
    note.textContent = '저장할 규격서를 선택하세요.';
    links.forEach((link,i)=>button('규격서 '+(i+1),()=>prepare(link.href)));
  });
})();
