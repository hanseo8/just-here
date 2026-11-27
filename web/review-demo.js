/* Public, memory-only customer UI simulator. Never grants a server identity. */
(function () {
  'use strict';
  if (!['/review-demo', '/review-demo.html'].includes(location.pathname)) return;
  const memory = new Map();
  const storage = {getItem: key => memory.get(key) ?? null,
    setItem: (key, value) => memory.set(key, String(value)), removeItem: key => memory.delete(key),
    clear: () => memory.clear(), key: index => [...memory.keys()][index] ?? null,
    get length() { return memory.size; }};
  // Fail closed before any customer scripts run if storage cannot be isolated.
  Object.defineProperty(window, 'localStorage', {value: storage});
  Object.defineProperty(window, 'sessionStorage', {value: storage});
  const uid = 'review_demo_memory_only', token = 'DEMO-NOT-A-SERVER-CREDENTIAL';
  let verified = false, applied = false, enrolled = false, survey = false;
  let receipts = [], payouts = [], nextId = 1;
  const photos = new Map();
  const now = () => new Date().toISOString();
  function snapshot() {
    const held = new Set(payouts.filter(p => p.status !== 'rejected').map(p => p.receipt_id));
    return {balance: receipts.filter(r => r.status === 'approved' && !held.has(r.id)).length * 300,
      pending_points: receipts.filter(r => r.status === 'pending').length * 300,
      receipts, payouts, my_titles: [], eligible_attributions: enrolled ? [{id:'demo-meal', place_name:'샘플 식당 / Sample restaurant',menu_name:'비빔밥 / Bibimbap'}] : [],
      identity:{required:true, configured:true, verified},
      reward_config:{enabled:true,reward_points:300}, payout_config:{enabled:true,amount_krw:300},
      pilot:{claim_limit:0}, beta_application:{applied},
      beta:{enrolled, approved_receipts:receipts.filter(r=>r.status==='approved').length,
        receipt_limit:42,required_receipts:3,survey_submitted:survey,bonus_eligible:false,
        ends_at:new Date(Date.now()+14*86400000).toISOString()}};
  }
  const response = (body, status=200) => new Response(JSON.stringify(body), {status,headers:{'Content-Type':'application/json','Cache-Control':'no-store'}});
  window.fetch = async function(input, options={}) {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const path=url.pathname, method=(options.method||'GET').toUpperCase();
    const body=options.body instanceof FormData ? options.body : JSON.parse(options.body||'{}');
    if(path==='/v1/auth/guest' && method==='POST') return response({uid,guest_token:token,auth_type:'demo'});
    if(path==='/v1/rewards/me' && method==='GET') return response(snapshot());
    if(path==='/v1/me' && method==='GET') return response({user:{recent_choices:[]}});
    if(path==='/v1/rewards/coupons' && method==='GET') return response({coupons:[]});
    if(path==='/v1/rewards/identity/start' && method==='POST') return response({identityVerificationId:'demo-identity',storeId:'demo',channelKey:'demo',expires_at:Math.floor(Date.now()/1000)+600});
    if(path==='/v1/rewards/identity/complete' && method==='POST') {verified=true;return response({uid,guest_token:token});}
    if(path==='/v1/rewards/beta/apply' && method==='POST') {
      if(!verified)return response({detail:'phone_identity_required'},403);
      applied=true;return response({ok:true});
    }
    if(path==='/v1/rewards/beta/survey' && method==='POST') {survey=true;return response({ok:true});}
    if(path==='/v1/rewards/receipts' && method==='POST') {
      if(!verified||!enrolled)return response({detail:'phone_identity_required'},403);
      const file=body.get('image');
      if(!file?.size||file.size>8*1024*1024)return response({detail:'invalid_image_size'},400);
      if(receipts.some(r=>r.demo_approval===body.get('approval_number')))return response({detail:'duplicate_or_daily_limit'},409);
      const receipt={id:'demo-r'+nextId++,place_name:'샘플 식당 / Sample restaurant',menu_name:'비빔밥',
        purchased_at:body.get('purchased_at'),created_at:now(),amount_krw:Number(body.get('amount_krw')),
        review_return:body.get('review_return'),review_note:String(body.get('review_note')||''),review_tags:[],
        status:'pending',reward_points:300,demo_approval:body.get('approval_number')};
      receipts.unshift(receipt);photos.set(receipt.id,file);return response({receipt});
    }
    const photo=path.match(/^\/v1\/rewards\/receipts\/(demo-r\d+)\/image$/);
    if(photo&&method==='GET')return photos.has(photo[1])?new Response(photos.get(photo[1])):response({detail:'not found'},404);
    if(path==='/v1/rewards/payouts'&&method==='POST') {
      const receipt=receipts.find(r=>r.id===body.receipt_id&&r.status==='approved');
      if(!receipt||payouts.some(p=>p.receipt_id===receipt.id&&p.status!=='rejected'))return response({detail:'not eligible'},409);
      const payout={id:'demo-p'+nextId++,receipt_id:receipt.id,status:'pending',amount_krw:300,account_tail:'0000',created_at:now()};
      payouts.unshift(payout);return response({payout});
    }
    // Includes admin, real auth, deletion, analytics and unrecognized destinations.
    // No fallback to original fetch is permitted, even for unknown requests.
    return response({detail:'Demo only: this request is disabled.'},403);
  };
  window.PortOne={requestIdentityVerification:async()=>({identityVerificationId:'demo-identity'})};
  if(window.JustHereNative) {
    window.JustHereNative.verifyRewardIdentity=async()=>({id:'demo-identity',uid,expires:Date.now()+600000});
    window.JustHereNative.resumeRewardIdentity=async()=>null;
  }
  document.addEventListener('DOMContentLoaded',()=>{
    const bar=document.createElement('section');bar.className='claim';bar.setAttribute('aria-label','Review demo controls');
    bar.innerHTML='<h1>테스트 체험 / Review demo</h1><p>운영 MY와 같은 화면을 샘플 데이터로 체험합니다. 실제 인증·적립·지급이 아니며 새로고침하면 초기화됩니다. 실제 개인정보를 입력하지 마세요.</p><p>Same customer screens, memory-only sample data. No real identity check, server upload or payment. No account required. Refresh resets all records.</p><div id="demo-controls"></div><p id="demo-status" role="status"></p>';
    document.querySelector('main').prepend(bar);
    const actions=[['샘플 본인확인 / Sample verification',()=>{verified=true;}],
      ['샘플 선정 / Enroll sample',()=>{verified=true;applied=true;enrolled=true;}],
      ['샘플 영수증 채우기 / Sample receipt',()=>{
        verified=true;applied=true;enrolled=true;
        const canvas=document.createElement('canvas');canvas.width=400;canvas.height=480;
        const ctx=canvas.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,400,480);ctx.fillStyle='black';ctx.font='20px sans-serif';
        ['SAMPLE - NOT A PURCHASE','Sample Restaurant','Bibimbap  KRW 12000','Demo approval '+nextId,'NO REAL PAYMENT'].forEach((s,i)=>ctx.fillText(s,20,60+i*65));
        canvas.toBlob(blob=>{const dt=new DataTransfer();dt.items.add(new File([blob],'sample-receipt.png',{type:'image/png'}));
          const input=document.getElementById('receipt-image');input.files=dt.files;input.dispatchEvent(new Event('change',{bubbles:true}));},'image/png');
        const form=document.getElementById('claim-form');form.elements.amount_krw.value='12000';form.elements.approval_number.value='DEMO'+String(nextId).padStart(6,'0');form.elements.review_return.value='maybe';form.elements.review_note.value='Sample review - no purchase.';
      }],
      ['검토 중 영수증 승인 / Approve sample',()=>{receipts.filter(r=>r.status==='pending').forEach(r=>r.status='approved');}],
      ['검토 중 영수증 반려 / Reject sample',()=>{receipts.filter(r=>r.status==='pending').forEach(r=>{r.status='rejected';r.admin_reason='샘플 반려 / Sample rejection';});}],
      ['샘플 지급 확인 중 / Processing',()=>{payouts.filter(p=>p.status==='pending').forEach(p=>p.status='processing');}],
      ['샘플 지급 완료 / Paid simulation',()=>{payouts.filter(p=>p.status==='processing').forEach(p=>p.status='paid');}],
      ['초기화 / Reset',()=>{location.reload();}]];
    for(const [label,action] of actions){const b=document.createElement('button');b.type='button';b.textContent=label;
      b.onclick=async()=>{action();await window.start();document.getElementById('demo-status').textContent='샘플 상태만 변경했습니다 / Sample state updated only.';};document.getElementById('demo-controls').append(b);}
    for(const form of document.querySelectorAll('#bank-form,#beta-payout-form'))for(const field of form.querySelectorAll('input:not([type=checkbox])')){
      field.defaultValue=field.name==='account'?'000000000000':field.name==='bank'?'Sample Bank':'Sample User';field.value=field.defaultValue;field.readOnly=true;
    }
    // Prevent leaving the isolated demo through account deletion or provider links.
    document.addEventListener('click',event=>{const a=event.target.closest('a[href]');if(!a)return;
      const url=new URL(a.href,location.href);if(url.pathname.includes('delete')||url.protocol==='mailto:'||url.protocol==='tel:'){event.preventDefault();document.getElementById('demo-status').textContent='Demo: no real account or personal data is stored. Refresh to erase sample records.';}},true);
  });
})();
