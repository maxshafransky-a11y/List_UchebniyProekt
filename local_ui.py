"""Локальная страница приёма и выгрузки документов."""

PAGE = '''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Документы в таблицу</title><link rel="icon" href="data:,">
<style>
:root{color-scheme:light;--ink:#182b29;--muted:#526663;--accent:#086355;--line:#c9d7d1;--paper:#f5f7f2}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 Georgia,serif}
header{background:#123b35;color:#fff;padding:26px max(24px,calc((100vw - 1000px)/2))}header p{margin:4px 0;color:#c7e3d7}h1{font-size:clamp(28px,4vw,40px);line-height:1.1;margin:0}main{max-width:1000px;margin:32px auto;padding:0 24px 64px;display:grid;grid-template-columns:1fr 1fr;gap:20px;align-items:start}
section{background:#fff;border:1px solid var(--line);border-radius:8px;padding:24px}h2{font-size:22px;margin:0 0 10px}p{margin:0 0 16px;color:var(--muted)}label{display:block;font-weight:bold;margin:16px 0 6px}input,select,button{font:inherit;max-width:100%}select,input[type=file]{width:100%;padding:10px;border:1px solid #90a9a1;border-radius:4px;background:white}button,.download{display:inline-block;border:0;border-radius:4px;background:var(--accent);color:white;padding:10px 17px;margin:18px 8px 0 0;cursor:pointer;text-decoration:none}button:disabled{opacity:.6;cursor:wait}.download{background:#244b43}small{display:block;color:var(--muted);margin-top:10px}#result{grid-column:1/-1}#result[hidden]{display:none}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:15px/1.5 Consolas,monospace;background:#f2f6f2;padding:14px;border-radius:4px}.note{font-size:14px}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #db9b31;outline-offset:2px}@media(max-width:700px){main{grid-template-columns:1fr}#result{grid-column:auto}}
</style></head><body><header><h1>Документы в таблицу</h1><p>Локальный приём, проверка и выгрузка</p></header>
<main><section><h2>Извлечь поля</h2><p>Выберите файл и подходящий сценарий. Результат с пропусками направляется на уточнение.</p>
<form id="process"><label for="scenario">Сценарий</label><select id="scenario" name="scenario"><option value="labeled_form">Подписанные поля</option><option value="clinic_registration">Регистрационная карточка клиники</option><option value="steel_pipes">Заявка на стальные трубы</option></select>
<label for="document">Документ</label><input id="document" name="file" type="file" required><small>Для подписанных полей: каждая строка в виде «Подпись: значение». Для карточки клиники нужны ФИО, Дата рождения (ДД.ММ.ГГГГ) и Телефон.</small><small>Сценарий труб использует настроенную модель и может передавать ей текст. Остальные сценарии работают локально.</small><button type="submit">Обработать документ</button></form></section>
<section><h2>Получить поисковый PDF</h2><p>Отдельно создайте PDF с текстовым слоем из документа или изображения.</p><form action="/api/convert" method="post" enctype="multipart/form-data"><label for="pdf-files">Файлы</label><input id="pdf-files" name="files" type="file" multiple required><button type="submit">Создать PDF или ZIP</button></form><small>Один файл выдаётся в PDF, несколько - в ZIP.</small></section>
<section id="result" hidden aria-live="polite"><h2>Результат</h2><p id="state"></p><pre id="details"></pre><div id="downloads"></div></section></main>
<script>
const form=document.querySelector('#process'), result=document.querySelector('#result'), state=document.querySelector('#state'), details=document.querySelector('#details'), downloads=document.querySelector('#downloads');
form.addEventListener('submit',async event=>{event.preventDefault();result.hidden=false;state.textContent='Обрабатываем документ...';details.textContent='';downloads.replaceChildren();const button=form.querySelector('button');button.disabled=true;
try{const response=await fetch('/api/process',{method:'POST',body:new FormData(form)});const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'Не удалось обработать документ');
if(data.status==='manual_review'){state.textContent='Требуется ручная проверка';details.textContent=(data.issues||[]).map(x=>x.message).join('\\n');return}
state.textContent=data.escalate?'Требуется уточнение':'Данные подготовлены';const parts=[];if(data.reasons&&data.reasons.length)parts.push('Причины:\\n'+data.reasons.join('\\n'));if(data.draft)parts.push('Черновик:\\n'+data.draft);if(data.fields)parts.push('Поля:\\n'+JSON.stringify(data.fields,null,2));if(data.positions)parts.push('Позиции:\\n'+JSON.stringify(data.positions,null,2));details.textContent=parts.join('\\n\\n');
if(!data.escalate&&data.csv&&/^[0-9a-f]{32}$/.test(data.id)){for(const ext of ['csv','xlsx']){const link=document.createElement('a');link.className='download';link.href='/api/results/'+data.id+'/'+ext;link.textContent='Скачать '+ext.toUpperCase();downloads.append(link)}}
}catch(error){state.textContent='Не удалось обработать документ';details.textContent=error.message}finally{button.disabled=false}});
</script></body></html>'''

# Рабочий интерфейс хранится отдельно от прежней страницы приёма.
from pathlib import Path

PAGE = Path(__file__).with_name('web_workbench.html').read_text(encoding='utf-8')
