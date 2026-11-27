"""Use temporary data; prove demo HTML does not grant production auth."""
import os
import tempfile
with tempfile.TemporaryDirectory() as folder:
    os.environ.update(DATA_DIR=folder,GUEST_SIGNING_SECRET='demo-test-only',ADMIN_TOKEN='demo-test-admin',KAKAO_REST_API_KEY=' ',GOOGLE_PLACES_PHOTOS='off')
    from fastapi.testclient import TestClient
    from backend.app.main import app
    client=TestClient(app)
    demo=client.get('/review-demo')
    assert demo.status_code==200
    assert demo.headers['cache-control']=='no-store'
    assert "connect-src 'none'" in demo.headers['content-security-policy']
    assert demo.text.index('review-demo.js') < demo.text.index('auth.js')
    assert 'review-demo.js' not in client.get('/my').text
    assert 'review-demo.js' not in client.get('/admin/rewards').text
    denied=client.get('/v1/rewards/me?uid=review_demo_memory_only',headers={'X-Guest-Token':'DEMO-NOT-A-SERVER-CREDENTIAL'})
    assert denied.status_code==401
    assert client.get('/v1/admin/rewards',headers={'X-Guest-Token':'DEMO-NOT-A-SERVER-CREDENTIAL'}).status_code==401
    print('PASS demo route: no-store/CSP, shared UI, unchanged MY/admin routes, fake token cannot access real rewards/admin.')
