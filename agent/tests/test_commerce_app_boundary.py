"""Current app must not accidentally publish the historical engines."""
import subprocess
import sys

def test_current_application_isolated_import_and_routes():
    code = '''
import sys
from agent.app.commerce_app import app
paths=app.openapi()['paths']
assert '/api/commerce-demo/search-agent-v2/turn' in paths
assert '/api/commerce-demo/workspace/conversations' in paths
for path in ['/agent/chat','/agent/rag-chat','/agent/recommendations/shops',
             '/api/commerce-demo/workspace/chat','/api/commerce-demo/workspace/run']:
    assert path not in paths, path
assert 'agent.app.main' not in sys.modules
from agent.app.api import commerce_demo,browser_identity
assert commerce_demo is browser_identity
'''
    subprocess.run([sys.executable,'-c',code],check=True,timeout=60)
