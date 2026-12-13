"""Runtime feature gates. Secrets stay on the server; paid providers are opt-in."""
import os

VERSION = '1.8.0'
def enabled(name):
    return os.getenv('ENABLE_'+name.upper(),'false').strip().lower() in ('1','true','yes','on')
def serverless():
    return os.getenv('JACK_SERVERLESS','').lower() in ('1','true') or os.getenv('VERCEL')=='1'
def credential(feature,name):
    return os.getenv(name,'').strip() if enabled(feature) else ''
def redis_credentials():
    # Use complete pairs; never mix a token from one database with another URL.
    for keys in (('UPSTASH_REDIS_REST_URL','UPSTASH_REDIS_REST_TOKEN'),('KV_REST_API_URL','KV_REST_API_TOKEN')):
        url,token=(os.getenv(key,'').strip() for key in keys)
        if url and token:return url.rstrip('/'),token
    return '',''
def redis_ready():
    return all(redis_credentials())
def origins():
    values={x.strip().rstrip('/') for x in os.getenv('FRONTEND_ORIGINS','http://localhost:8000,http://127.0.0.1:8000').split(',') if x.strip()}
    # Exact Vercel deployment names, never a wildcard for all vercel.app sites.
    for key in ('VERCEL_URL','VERCEL_BRANCH_URL','VERCEL_PROJECT_PRODUCTION_URL'):
        if os.getenv(key):values.add('https://'+os.environ[key].strip().removeprefix('https://').rstrip('/'))
    return values
def database_provider():
    return os.getenv('JACK_DATABASE_PROVIDER','postgresql').lower() if os.getenv('DATABASE_URL') else 'sqlite'
