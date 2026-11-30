'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');
const {webcrypto} = require('node:crypto');
const {structuredFields} = require('../server/closed-loop/bitable-fields.js');

const root = path.resolve(__dirname,'../business-loop-diagnosis');
const location = new URL('https://qiaoboose.com/business-loop-diagnosis/');
const window = {location};
window.parent = window;
const scope = vm.createContext({
  window,location,crypto:webcrypto,URLSearchParams,screen:{width:390,height:844},
  navigator:{userAgent:'QA',language:'zh-CN'},document:{querySelector:() => null,referrer:''},
  getComputedStyle:() => ({getPropertyValue:() => '#ffffff'})
});
for (const file of ['questions.js','rules.js','report-details.js','transport.js','report-graphics.js']) {
  vm.runInContext(readFileSync(path.join(root,file),'utf8'),scope,{filename:file});
}
const api = window.ClosedLoop;
const report = answers => api.describeDiagnosis(answers,api.diagnose(answers));
const keys = ['direction','forecast','demand','product','acquisition','ai'];
const baseline = {
  scope:'business',scenario:'exploring',direction:'defined',marketCeiling:'rough',marketEntry:'rough',
  marketCycle:'rough',userScenario:'specific',demand:'trial',offer:'draft',delivery:'trial',acquisition:'steady',aiUse:'none'
};

test('付款冲突先核实同一项业务，再按需要补问获客证据',() => {
  for (const decision of [undefined,'unpaid','paid','completed']) {
    const facts = {...baseline,stagePayment:decision};
    const fields = Array.from(api.evidenceFields(facts),field => field.id);
    assert.ok(fields.includes('stagePayment'));
    if (!decision || decision === 'unpaid') assert.ok(!fields.includes('acquisitionProof'));
    else assert.ok(fields.indexOf('acquisitionProof') > fields.indexOf('stagePayment'));
    if (decision === 'unpaid') {
      const result = report({...facts,acquisitionProof:'repeat'});
      assert.equal(result.map.find(axis => axis.key === 'acquisition').score,0);
      assert.notEqual(result.closure[1].status,'done');
    }
  }
});

test('旧版答卷也能按实际业务环入库',() => {
  const result = report(baseline);
  const record = api.transport.prepare(baseline,result,null);
  const axis = result.map.find(row => row.key === result.priorityAxis);
  assert.equal(record.computed.priority_label,axis.label);
  record.computed.priority_label = result.priorityLabel;
  assert.equal(structuredFields(record)['优先业务环'],axis.label);
  const legacy = {timestamp:record.timestamp,computed:{priority_label:'做产品'}};
  assert.equal(structuredFields(legacy)['优先业务环'],'做产品');
});

test('零分与单轴非零在雷达图上按实际坐标绘制',() => {
  for (const scores of [[0,0,0,0,0],[3,0,0,0,0]]) {
    let points = [], fills = [];
    const ctx = {beginPath(){points=[];},moveTo(x,y){points.push([x,y]);},lineTo(x,y){points.push([x,y]);},
      fill(){fills.push(points.slice());},setTransform(){},clearRect(){},closePath(){},arc(){},stroke(){},fillText(){}};
    api.drawRadar({getContext:() => ctx,width:960,height:700},scores.map(score => ({score,label:'环节'})));
    assert.equal(fills[0].length,5);
    for (const [i,point] of fills[0].entries()) assert.equal(Math.round(Math.hypot(point[0]-240,point[1]-177)),scores[i]*22);
  }
});

test('2400 份按界面实际分支作答的模拟答卷贯穿诊断、上船卡和入库',() => {
  let seed = 27112026;
  function choose(items) {
    seed = (Math.imul(1664525,seed) + 1013904223) >>> 0;
    return items[Math.floor(seed / 0x100000000 * items.length)];
  }
  const stages = new Set(), priorities = new Set();
  for (let i = 0; i < 2400; i++) {
    const a = {scope:'business'};
    for (const field of [api.questions.scenario,...api.businessFields]) a[field.id] = choose(Object.keys(field.options));
    // Reserve a portion for mature businesses, which are less likely under uniform sampling.
    if (i % 6 === 0) Object.assign(a,{delivery:'steady',acquisition:'steady',deliveryProof:'consistent',acquisitionProof:'repeat'});
    for (let n = 0; n < 25; n++) {
      const missing = api.evidenceFields(a).find(field => field.required && !a[field.id]);
      if (!missing) break;
      a[missing.id] = missing.options ? choose(Object.keys(missing.options)) : '模拟新模式，已联系目标客户';
    }
    assert.ok(api.evidenceFields(a).every(field => !field.required || a[field.id]));
    const result = report(a);
    stages.add(result.stage);
    if (result.priorityAxis) priorities.add(result.priorityAxis);
    assert.deepEqual(Array.from(result.map,x => x.key),keys);
    const current = result.path.filter(row => row.schedule === 'current');
    assert.equal(current.length,result.priorityAxis ? 1 : 0);
    if (current.length) assert.equal(current[0].key,result.priorityAxis);
    else assert.ok(result.title && result.action && result.check);
    assert.ok(result.path.filter(row => row.schedule === 'parallel').length <= 1);
    for (const row of result.path) {
      const seen = new Set([row.key]);
      let next = row.afterKey;
      while (next) {
        assert.ok(!seen.has(next)); seen.add(next);
        const parent = result.path.find(item => item.key === next);
        assert.ok(parent); next = parent.afterKey;
      }
    }
    const payload = api.transport.prepare(a,result,result.voyage);
    const columns = structuredFields(payload);
    assert.equal(columns['优先业务环'],current[0]?.label);
    for (const axis of result.map) {
      assert.ok(Number.isInteger(axis.score) && axis.score >= 0 && axis.score <= 5);
      assert.equal(columns[axis.label + '评分'],axis.score);
    }
    for (const field of api.evidenceFields(a)) {
      if (a[field.id]) assert.equal(payload.answer_details[field.id].value,field.options?.[a[field.id]] || a[field.id]);
    }
    if (result.voyage) {
      const card = api.voyageCardDetails(result,result.voyage);
      assert.ok(card.stage && card.boarding.length);
    }
    if (['repeat','scale'].includes(result.stage)) assert.ok(result.closure.every(item => item.status === 'done'));
  }
  assert.deepEqual([...stages].sort(),['early','repeat','scale']);
  assert.deepEqual([...priorities].sort(),[...keys].sort());
});

test('上船卡回写校验与按报告编号更新飞书记录',async () => {
  const {fieldSchema,boardingFieldNames} = require('../server/closed-loop/bitable-fields.js');
  const handleSubmission = require('../server/closed-loop/api/submit-closed-loop.js');
  const schemaNames = new Set(fieldSchema.map(([name]) => name));
  for (const name of boardingFieldNames) assert.ok(schemaNames.has(name));
  assert.equal(typeof api.transport.updateBoardingCard,'function');

  const call = async body => {
    let status = 0, out = '';
    const req = {
      method:'POST',
      headers:{origin:'https://qiaoboose.com','content-type':'application/json'},
      body
    };
    const res = {
      setHeader() {},
      writeHead(code) { status = code; return this; },
      end(chunk) { out = chunk || ''; }
    };
    await handleSubmission(req,res);
    return {status,json:out ? JSON.parse(out) : null};
  };

  // Invalid boarding card payloads rejected with 422
  const bad = await call({action:'boarding_card',submission_id:'bad',name:'测试',problem:''});
  assert.equal(bad.status,422);
  const emptyName = await call({action:'boarding_card',submission_id:'cl1_dcf01d81-2f0b-4964-901d-64dbc17aa1c4',name:'   ',problem:'问题'});
  assert.equal(emptyName.status,422);
  const badImg = await call({action:'boarding_card',submission_id:'cl1_dcf01d81-2f0b-4964-901d-64dbc17aa1c4',name:'沐昕',problem:'',image_data_url:'data:image/png;base64,bm90LXBuZw=='});
  assert.equal(badImg.status,422);

  // Mock Feishu API to verify ensureBoardingFields + upload_all + records/search + PUT record update
  const prevEnv = {
    FEISHU_APP_ID:process.env.FEISHU_APP_ID,
    FEISHU_APP_SECRET:process.env.FEISHU_APP_SECRET,
    FEISHU_BITABLE_APP_TOKEN:process.env.FEISHU_BITABLE_APP_TOKEN
  };
  const prevFetch = global.fetch;
  const calls = [];
  process.env.FEISHU_APP_ID = 'cli_test';
  process.env.FEISHU_APP_SECRET = 'sec_test';
  process.env.FEISHU_BITABLE_APP_TOKEN = 'app_test';
  global.fetch = async (url,opts) => {
    const body = typeof opts.body === 'string' ? JSON.parse(opts.body) : opts.body || null;
    calls.push({url,method:opts.method,body});
    if (url.endsWith('/auth/v3/tenant_access_token/internal')) {
      return {json:async () => ({code:0,tenant_access_token:'t_mock'})};
    }
    if (url.includes('/fields?')) {
      return {json:async () => ({code:0,data:{items:[{field_name:'报告编号'}]}} )};
    }
    if (url.endsWith('/fields')) {
      return {json:async () => ({code:0,data:{field:{field_id:'fld_new'}}})};
    }
    if (url.endsWith('/drive/v1/medias/upload_all')) {
      return {json:async () => ({code:0,data:{file_token:'ft_mock_png'}} )};
    }
    if (url.endsWith('/records/search')) {
      return {json:async () => ({code:0,data:{items:[{record_id:'recMock123456'}]}} )};
    }
    if (url.endsWith('/records/recMock123456') && opts.method === 'PUT') {
      return {json:async () => ({code:0,data:{record:{record_id:'recMock123456'}}})};
    }
    throw new Error('Unexpected fetch: ' + opts.method + ' ' + url);
  };
  const tinyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
  try {
    const ok = await call({
      action:'boarding_card',
      submission_id:'cl1_dcf01d81-2f0b-4964-901d-64dbc17aa1c4',
      name:'沐昕',
      problem:'担心方向还没收敛',
      image_data_url:tinyPng
    });
    assert.equal(ok.status,200);
    assert.equal(ok.json.ok,true);
    assert.equal(ok.json.image_saved,true);
    assert.equal(ok.json.record_id,'recMock123456');
    const createdFields = calls.filter(c => c.url.endsWith('/fields') && c.method === 'POST').map(c => c.body.field_name);
    assert.deepEqual(createdFields,['上船卡图片','上船卡名字','最担心或仍有疑问的问题']);
    assert.ok(calls.some(c => c.url.endsWith('/drive/v1/medias/upload_all') && c.body instanceof FormData));
    const putCall = calls.find(c => c.method === 'PUT');
    assert.deepEqual(putCall.body.fields,{
      '上船卡名字':'沐昕',
      '最担心或仍有疑问的问题':'担心方向还没收敛',
      '上船卡图片':[{file_token:'ft_mock_png'}]
    });
  } finally {
    global.fetch = prevFetch;
    for (const [k,v] of Object.entries(prevEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
});

test('无 roundRect 和 toBlob 的老手机/微信内核也能生成上船卡 dataUrl 与 Blob',async () => {
  const result = report({...baseline,stagePayment:'unpaid'});
  const ctx = {
    font:'',fillStyle:'',strokeStyle:'',lineWidth:1,lineJoin:'round',globalAlpha:1,textAlign:'left',textBaseline:'top',
    measureText:text => ({width:String(text).length * 20}),
    save(){},restore(){},translate(){},beginPath(){},closePath(){},moveTo(){},lineTo(){},arcTo(){},arc(){},
    fill(){},stroke(){},fillRect(){},fillText(){}
  };
  const tinyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
  scope.atob = b64 => Buffer.from(b64,'base64').toString('binary');
  scope.Blob = Blob;
  scope.document.createElement = tag => {
    assert.equal(tag,'canvas');
    return {
      width:0,height:0,
      getContext:() => ctx,
      toDataURL:() => tinyPng
    };
  };
  const blob = await api.voyageImage(result,result.voyage,{
    name:'手机测试',baselineDate:'2026/11/30',problem:'测试微信端保存',reference:'cl1_dcf01d81-2f0b-4964-901d-64dbc17aa1c4'
  });
  assert.ok(blob instanceof Blob);
  assert.ok(blob.size > 0);
  assert.equal(blob.dataUrl,tinyPng);
});
