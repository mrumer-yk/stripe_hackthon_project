from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

@app.get('/healthz')
def health():
    return {'status': 'ok', 'stage': 'hosting-check'}

@app.get('/', response_class=HTMLResponse)
def home():
    return '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ScopePay | Hosting check</title>
<style>body{background:linear-gradient(135deg,#10162c,#25235b);color:white;font:17px/1.6 system-ui;margin:0;min-height:100vh;display:grid;place-items:center}main{width:min(80%,540px);padding:36px 5%;border:1px solid #62658a;border-radius:24px;background:#151e39}b,a{color:#86efd0}h1{font-size:clamp(30px,5vw,48px);line-height:1.1}p{color:#c4cce2}</style>
<main><b>ScopePay · Hosting check</b><h1>Python is responding.</h1><p>FastAPI is online. Payments, AI and database connections have not been tested.</p><a href="/healthz">View health response →</a></main></html>'''
