"""Runtime feature gates. Secrets stay on the server; paid providers are opt-in."""
import os

VERSION = '1.8.0'
def enabled(name):
    return os.getenv('ENABLE_'+name.upper(),'false').strip().lower() in ('1','true','yes','on')
def serverless():
    return os.getenv('JACK_SERVERLESS','').lower() in ('1','true') or os.getenv('VERCEL')=='1'
def credential(feature,name):
    return os.getenv(name,'').strip() if enabled(feature) else ''
def redis_ready():
    return bool(os.getenv('UPSTASH_REDIS_REST_URL') and os.getenv('UPSTASH_REDIS_REST_TOKEN'))
def origins():
    values={x.strip().rstrip('/') for x in os.getenv('FRONTEND_ORIGINS','http://localhost:8000,http://127.0.0.1:8000').split(',') if x.strip()}
    # Exact Vercel deployment names, never a wildcard for all vercel.app sites.
    for key in ('VERCEL_URL','VERCEL_BRANCH_URL','VERCEL_PROJECT_PRODUCTION_URL'):
        if os.getenv(key):values.add('https://'+os.environ[key].strip().removeprefix('https://').rstrip('/'))
    return values
def database_provider():
    return os.getenv('JACK_DATABASE_PROVIDER','postgresql' if os.getenv('DATABASE_URL') else 'sqlite').lower()
