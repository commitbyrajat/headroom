"""Finalize independent sequence artifacts and record their individual receipts."""
import concurrent.futures
import json
import subprocess
from pathlib import Path

OUT=Path(__file__).resolve().parent
MANIFEST=json.loads((OUT/'manifest.json').read_text())
CLI='/Users/rajatnigam/.agents/skills/archify/bin/archify.mjs'
SNAPSHOT=OUT/'source-snapshot'

def finalize(item):
    folder=Path(item['candidate']).parent
    command=['node',CLI,'finalize','sequence',item['candidate'],item['output'],'--repo-root',str(SNAPSHOT),'--quality','showcase','--json']
    result=subprocess.run(command,capture_output=True,text=True)
    (folder/'finalize.log').write_text(result.stdout+result.stderr)
    try:
        receipt=json.loads(result.stdout)
    except ValueError:
        receipt={'status':'fail','diagnostics':[{'code':'unexpected-output','message':result.stderr[-1000:]}]}
    summary={'slug':item['slug'],'exit_code':result.returncode,'status':receipt.get('status'),'gates':receipt.get('gates'),
             'diagnostics':receipt.get('diagnostics',[]),'layoutReviewRecommendation':receipt.get('layoutReviewRecommendation'),
             'receipt':receipt.get('evidence',{}).get('summaryReceipt')}
    print(json.dumps(summary),flush=True)
    return summary

with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    summaries=list(pool.map(finalize,MANIFEST['diagrams']))
(OUT/'batch-results.json').write_text(json.dumps(summaries,indent=2)+'\n')
print('Completed:',sum(row['exit_code']==0 for row in summaries),'of',len(summaries),flush=True)
