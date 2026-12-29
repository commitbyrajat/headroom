"""Build the local catalog and aggregate artifact-bound Archify receipts."""
from collections import defaultdict
from hashlib import sha256
from html import escape
import json
from pathlib import Path

OUT=Path(__file__).resolve().parent
ROOT=Path.cwd()
manifest=json.loads((OUT/'manifest.json').read_text())
rows=[]
for item in manifest['diagrams']:
    folder=Path(item['candidate']).parent
    candidate=json.loads(Path(item['candidate']).read_text())
    receipt=json.loads((folder/(item['slug']+'.finalize.json')).read_text())
    assert receipt['status']=='pass',item['slug']
    validation=receipt['stages']['validate']['receipt']['validation']
    assert validation['checksPassed']==validation['checkCount']==9
    assert validation['errors']==validation['warnings']==0
    assert all(stage['status']=='pass' for stage in receipt['stages'].values())
    artifact=Path(item['output'])
    assert sha256(artifact.read_bytes()).hexdigest()==receipt['artifact']['sha256']
    assert sha256(Path(item['candidate']).read_bytes()).hexdigest()==receipt['specification']['sha256']
    item['steps']=len(candidate['messages'])
    item['participants']=len(candidate['participants'])
    rows.append({
      **item,'html':str(artifact.relative_to(OUT)),
      'specification_sha256':receipt['specification']['sha256'],
      'artifact_sha256':receipt['artifact']['sha256'],
      'validation':validation,'browser_evidence':'passed','visual_review':'not_requested',
      'receipt':str((folder/(item['slug']+'.finalize-summary.json')).relative_to(OUT)),
      'browser_receipt':str((folder/(item['slug']+'.browser-check.json')).relative_to(OUT)),
      'layout_review':receipt.get('layoutReviewRecommendation'),
      'notes':candidate['cards'][1]['items'],
    })
collection={'diagram_type':'sequence','count':len(rows),'repository':manifest['repository'],
            'snapshot_note':'An isolated local Git snapshot, not upstream project history. The example.invalid origin is only a reserved identity for local-only source evidence.',
            'validation':'9/9 showcase checks per diagram; zero errors and warnings',
            'browser_evidence':'passed for all diagrams','visual_review':'not_requested',
            'diagrams':rows}
(OUT/'collection-receipt.json').write_text(json.dumps(collection,indent=2)+'\n')
(OUT/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
groups=defaultdict(list)
for row in rows:
    groups[row['group']].append(row)
sections=[]
for group,items in groups.items():
    cards=[]
    for item in items:
        number=item['slug'].split('-')[0]
        cards.append(f'''<article class="operation" data-search="{escape((group+' '+item['title']+' '+item['condition']).lower(),quote=True)}">
          <div class="card-top"><span class="number">{number}</span><span class="category">{escape(group)}</span></div>
          <h3>{escape(item['title'])}</h3><p>{escape(item['condition'])}</p>
          <div class="card-bottom"><span>{item['participants']} participants · {item['steps']} messages</span><a href="{escape(item['html'])}">View sequence <span aria-hidden="true">↗</span></a></div>
        </article>''')
    sections.append(f'<section class="group"><h2>{escape(group)}</h2><div class="grid">'+''.join(cards)+'</div></section>')
page='''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Headroom PII · Operation sequences</title>
<style>
:root{color-scheme:light dark;--bg:#f5f6f2;--panel:#fff;--ink:#172c32;--muted:#5a6f74;--line:#dce5df;--accent:#08796c;--soft:#e6f3ed;--shadow:0 7px 25px #193c2210}
@media(prefers-color-scheme:dark){:root{--bg:#101a1d;--panel:#17262b;--ink:#e5efed;--muted:#a0b6b7;--line:#2b4449;--accent:#78d8bd;--soft:#1f3d38;--shadow:none}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}main{max-width:1320px;margin:auto;padding:48px 32px 64px}a{color:var(--accent)}a:focus-visible,input:focus-visible{outline:3px solid var(--accent);outline-offset:4px}.eyebrow{color:var(--accent);font-size:12px;letter-spacing:.16em;text-transform:uppercase;font-weight:750}h1{font-family:Georgia,serif;font-size:clamp(34px,5vw,62px);font-weight:500;line-height:1.08;max-width:850px;margin:18px 0}header>p{max-width:850px;color:var(--muted);font-size:18px}.status{display:flex;gap:12px;flex-wrap:wrap;margin:24px 0 30px}.status span{border:1px solid var(--line);border-radius:99px;padding:7px 13px;font-size:13px;background:var(--panel)}.notice{border-left:3px solid var(--accent);padding:14px 18px;background:var(--soft);max-width:1050px;margin:0 0 30px}.notice p{margin:0 0 7px}.notice p:last-child{margin:0}.toolbar{display:flex;justify-content:space-between;align-items:center;gap:20px;flex-wrap:wrap;border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:20px 0;margin:30px 0}label{display:flex;align-items:center;gap:12px}input{width:min(380px,65vw);padding:11px 14px;background:var(--panel);border:1px solid var(--line);color:var(--ink);font:inherit;border-radius:8px}.meta{color:var(--muted);font-size:13px}.group{margin-top:36px}h2{font-size:21px;margin-bottom:17px}.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px}.operation{background:var(--panel);padding:22px;border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow);display:flex;flex-direction:column;min-height:230px}.card-top{display:flex;align-items:center;gap:12px}.number{width:31px;height:31px;border-radius:50%;background:var(--soft);color:var(--accent);display:grid;place-items:center;font-weight:750;font-size:12px}.category{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.08em}h3{font-size:18px;line-height:1.3;margin:17px 0 9px}.operation p{font-size:13px;color:var(--muted);margin:0 0 22px}.card-bottom{display:flex;gap:8px;justify-content:space-between;align-items:end;margin-top:auto}.card-bottom span{font-size:11px;color:var(--muted)}.card-bottom a{font-size:13px;font-weight:700;white-space:nowrap}.card-bottom a span{color:var(--accent)}footer{margin-top:48px;border-top:1px solid var(--line);padding-top:24px;max-width:100%;color:var(--muted);font-size:13px}footer code{overflow-wrap:anywhere}code{font-size:.9em}[hidden]{display:none!important}#empty{padding:30px 0;color:var(--muted)}@media(max-width:1040px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:650px){main{padding:28px 18px}.grid{grid-template-columns:1fr}.toolbar{align-items:start}label{flex-direction:column;align-items:start;width:100%}input{width:100%}.operation{min-height:215px}}@media print{input,.toolbar{display:none}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.operation{break-inside:avoid;box-shadow:none}}
</style></head><body><main>
<header><div class="eyebrow">Local gateway · Headroom 0.44.0</div><h1>Every operation,<br>one sequence at a time.</h1>
<p>Follow requests from curl through PII protection, Headroom compression and LiteLLM. Explore Redis, native Memory and CCR tools, public probes, metrics and protection failures.</p>
<div class="status"><span>22 sequence diagrams</span><span>Source-linked participants</span><span>22 / 22 browser checks passed</span><span>Static diagrams · no motion</span></div></header>
<aside class="notice"><p><strong>Start with <a href="02-chat-json/02-chat-json.html">the protected JSON chat sequence</a>.</strong> Memory and CCR can run independently. Response-cache HIT/MISS diagrams apply when both are disabled; the stateful path bypasses that cache.</p>
<p>Health and metrics are public. Chat requests keep authentication. PII aliases are temporary; persistent Memory/CCR bundles are encrypted in their separate Redis service.</p></aside>
<div class="toolbar"><label for="search">Find an operation <input id="search" type="search" placeholder="Search memory, Redis, streaming…" autocomplete="off"></label><span id="count" class="meta" aria-live="polite">22 operations</span></div>
'''+''.join(sections)+'''
<p id="empty" hidden>No matching operations. Try a shorter search.</p>
<footer><p><strong>Validation:</strong> each diagram passed 9/9 showcase artifact checks, source-evidence verification and real-browser tests. Optional perceptual review was not requested. These diagrams explain code paths, not measured execution traces.</p>
<p>Specifications, artifact hashes and per-diagram receipts: <a href="collection-receipt.json">collection-receipt.json</a>. The <a href="source-snapshot/SNAPSHOT.md">source snapshot</a> is isolated from your project; its reserved <code>example.invalid</code> origin is a local-only identity, not a remote repository.</p>
<p>Each standalone Archify viewer supports light/dark themes and image/SVG export. No gateway token, LiteLLM key, state encryption key or real prompt data is embedded.</p></footer>
</main><script>
const search=document.querySelector('#search');
search.addEventListener('input',()=>{const term=search.value.trim().toLowerCase();let count=0;document.querySelectorAll('.operation').forEach(card=>{card.hidden=!card.dataset.search.includes(term);if(!card.hidden)count++});document.querySelectorAll('.group').forEach(group=>{group.hidden=![...group.querySelectorAll('.operation')].some(card=>!card.hidden)});document.querySelector('#count').textContent=count+' operations';document.querySelector('#empty').hidden=count!==0});
</script></body></html>'''
(OUT/'index.html').write_text(page)
relative=OUT.relative_to(ROOT)
md=['# Headroom operation sequences','',f'Open the [sequence diagram catalog]({relative}/index.html) to browse all **22** source-linked Archify diagrams. Each diagram is standalone HTML with light/dark themes and image/SVG export.','',
'| Operation | Diagram |','| --- | --- |']
for item in rows:
 md.append(f"| {item['title']} | [Open sequence]({relative}/{item['html']}) |")
md+=['','All diagrams passed **9/9 showcase checks**, with zero errors/warnings, source-evidence validation and real-browser checks. Optional perceptual review: **not requested**.',
 '',f'[Specification/artifact hashes and individual receipts]({relative}/collection-receipt.json).',
 '', 'The source is pinned to an isolated, credential-free local snapshot at `'+manifest['repository']['revision']+'`. Its reserved `example.invalid` origin is a local-only documentation identity, not upstream Git history.',
 '', 'Memory and CCR are independent features. Cache HIT/MISS applies with both off; either on bypasses response caching. Probes/metrics are public, and chat keeps authentication. Conditional branches describe alternatives, not multiple responses from one request.','']
(ROOT/'SEQUENCES.md').write_text('\n'.join(md))
(OUT/'README.md').write_text('\n'.join(md).replace(str(relative)+'/', ''))
print('Catalog:',OUT/'index.html')
print('Verified:',len(rows),'specification hashes, artifact hashes, complete showcase receipts and browser results.')
