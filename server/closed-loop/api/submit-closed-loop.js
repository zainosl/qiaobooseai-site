'use strict';

const {boardingFieldSchema,structuredFields} = require('../bitable-fields.js');

const allowedOrigins = new Set(['https://qiaoboose.com','https://www.qiaoboose.com']);
const feishuBase = 'https://open.feishu.cn/open-apis';
const tableId = 'tblyMFvP8p0K8hIY';
const fieldName = '文本';
const maxBytes = 2 * 1024 * 1024;
const maxImageBytes = Math.floor(1.5 * 1024 * 1024);
const submissionPattern = /^cl1_([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/i;
const recordIdPattern = /^rec[a-zA-Z0-9]{6,40}$/;
const pngDataUrlPrefix = /^data:image\/png;base64,([A-Za-z0-9+/=\s]+)$/;
const pngMagic = Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]);
const object = value => value && typeof value === 'object' && !Array.isArray(value);
let boardingFieldsReady = false;

function send(res,status,body) {
  res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});
  res.end(JSON.stringify(body));
}

async function readBody(req) {
  if (req.body !== undefined) {
    const text = typeof req.body === 'string' ? req.body : JSON.stringify(req.body);
    if (Buffer.byteLength(text) > maxBytes) return null;
    return JSON.parse(text);
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size <= maxBytes) chunks.push(chunk);
  }
  if (size > maxBytes) return null;
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function formatRecord(record) {
  const {submission_id,timestamp,source,utm_source,utm_campaign,frontend_version,answers,answer_labels,answer_details,computed} = record;
  const {calibrated_stage,priority_problem,voyage_topic} = computed;
  return [
    '报告编号 · ' + submission_id,
    '提交时间 · ' + timestamp,
    '来源 · ' + (source || '商业闭环诊断'),
    '当前阶段 · ' + calibrated_stage,
    '本轮行动 · ' + priority_problem,
    ...(voyage_topic ? ['航海专题 · ' + voyage_topic] : []),
    '',
    '答卷与诊断数据',
    JSON.stringify({submission_id,timestamp,source,utm_source,utm_campaign,frontend_version,answers,answer_labels,answer_details,computed})
  ].join('\n');
}

async function feishuRequest(path,{method = 'POST',body,token,signal}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = 'Bearer ' + token;
  const response = await fetch(feishuBase + path,{
    method,headers,
    ...(body !== undefined ? {body:JSON.stringify(body)} : {}),
    signal
  });
  return response.json();
}

async function getFeishuContext(signal) {
  const {FEISHU_APP_ID,FEISHU_APP_SECRET,FEISHU_BITABLE_APP_TOKEN} = process.env;
  if (!FEISHU_APP_ID || !FEISHU_APP_SECRET || !FEISHU_BITABLE_APP_TOKEN) throw new Error('missing_config');
  const access = await feishuRequest('/auth/v3/tenant_access_token/internal',{
    body:{app_id:FEISHU_APP_ID,app_secret:FEISHU_APP_SECRET},signal
  });
  if (access.code !== 0 || !access.tenant_access_token) {
    throw new Error('feishu_auth_' + (Number(access.code) || 'unavailable'));
  }
  const tablePath = '/bitable/v1/apps/' + encodeURIComponent(FEISHU_BITABLE_APP_TOKEN) + '/tables/' + tableId;
  return {token:access.tenant_access_token,appToken:FEISHU_BITABLE_APP_TOKEN,tablePath};
}

async function ensureBoardingFields(tablePath,token,signal) {
  if (boardingFieldsReady) return;
  const listed = await feishuRequest(tablePath + '/fields?page_size=100',{method:'GET',token,signal});
  if (listed.code !== 0 || !Array.isArray(listed.data?.items)) {
    throw new Error('feishu_fields_' + (Number(listed.code) || 'unavailable'));
  }
  const existing = new Set(listed.data.items.map(item => item.field_name));
  for (const [name,type] of boardingFieldSchema) {
    if (existing.has(name)) continue;
    const created = await feishuRequest(tablePath + '/fields',{
      method:'POST',token,signal,body:{field_name:name,type}
    });
    if (created.code !== 0) {
      throw new Error('feishu_field_create_' + (Number(created.code) || 'unavailable'));
    }
  }
  boardingFieldsReady = true;
}

function decodePngDataUrl(dataUrl) {
  if (!dataUrl) return null;
  if (typeof dataUrl !== 'string') return false;
  const match = dataUrl.match(pngDataUrlPrefix);
  if (!match) return false;
  const buf = Buffer.from(match[1],'base64');
  if (!buf.length || buf.length > maxImageBytes) return false;
  if (buf.length < 8 || !buf.subarray(0,8).equals(pngMagic)) return false;
  return buf;
}

async function uploadCardImage(appToken,token,pngBuffer,fileName,signal) {
  const form = new FormData();
  form.append('file_name',fileName);
  form.append('parent_type','bitable_image');
  form.append('parent_node',appToken);
  form.append('size',String(pngBuffer.length));
  form.append('file',new Blob([pngBuffer],{type:'image/png'}),fileName);
  const response = await fetch(feishuBase + '/drive/v1/medias/upload_all',{
    method:'POST',
    headers:{Authorization:'Bearer ' + token},
    body:form,
    signal
  });
  const res = await response.json();
  if (res.code === 0 && res.data?.file_token) return res.data.file_token;
  throw new Error('feishu_upload_' + (Number(res.code) || 'unavailable'));
}

async function saveRecord(fields,clientToken) {
  const signal = AbortSignal.timeout(9500);
  const {token,tablePath} = await getFeishuContext(signal);
  const creation = await feishuRequest(tablePath + '/records?client_token=' + clientToken,{
    token,signal,body:{fields}
  });
  if (creation.code === 0 && creation.data?.record?.record_id) return creation.data.record.record_id;
  throw new Error('feishu_write_' + (Number(creation.code) || 'unavailable'));
}

async function updateBoardingCard({submission_id,record_id,name,problem,pngBuffer}) {
  const signal = AbortSignal.timeout(20000);
  const {token,appToken,tablePath} = await getFeishuContext(signal);
  await ensureBoardingFields(tablePath,token,signal);
  let targetId = '';
  const search = await feishuRequest(tablePath + '/records/search',{
    method:'POST',token,signal,
    body:{
      filter:{
        conjunction:'and',
        conditions:[{field_name:'报告编号',operator:'is',value:[submission_id]}]
      },
      field_names:['报告编号'],
      page_size:5
    }
  });
  if (search.code === 0 && Array.isArray(search.data?.items) && search.data.items.length) {
    targetId = search.data.items[0].record_id || '';
  }
  if (!targetId && typeof record_id === 'string' && recordIdPattern.test(record_id)) {
    const fetched = await feishuRequest(tablePath + '/records/' + encodeURIComponent(record_id),{
      method:'GET',token,signal
    });
    const storedId = fetched.data?.record?.fields?.['报告编号'];
    const normalized = Array.isArray(storedId) ? storedId.map(x => x?.text || x).join('') : String(storedId || '');
    if (fetched.code === 0 && normalized.trim() === submission_id) {
      targetId = record_id;
    }
  }
  if (!targetId) throw new Error('feishu_record_not_found');
  const fields = {'上船卡名字':name,'最担心或仍有疑问的问题':problem};
  let imageSaved = false;
  if (pngBuffer) {
    try {
      const fileName = '商业闭环诊断-上船卡-' + submission_id + '.png';
      const fileToken = await uploadCardImage(appToken,token,pngBuffer,fileName,signal);
      fields['上船卡图片'] = [{file_token:fileToken}];
      imageSaved = true;
    } catch (uploadError) {
      console.warn('[closed-loop:boarding:upload]',submission_id,uploadError?.message || 'upload_failed');
    }
  }
  const updated = await feishuRequest(tablePath + '/records/' + encodeURIComponent(targetId),{
    method:'PUT',token,signal,body:{fields}
  });
  if (updated.code === 0 && updated.data?.record?.record_id) {
    return {recordId:updated.data.record.record_id,imageSaved};
  }
  throw new Error('feishu_update_' + (Number(updated.code) || 'unavailable'));
}

module.exports = async function handleSubmission(req,res) {
  const origin = req.headers.origin;
  if (!allowedOrigins.has(origin)) return send(res,403,{ok:false,error:'origin_denied'});
  res.setHeader('Access-Control-Allow-Origin',origin);
  res.setHeader('Vary','Origin');
  if (req.method === 'OPTIONS') {
    res.setHeader('Access-Control-Allow-Methods','POST, OPTIONS');
    res.setHeader('Access-Control-Allow-Headers','Content-Type');
    return res.writeHead(204).end();
  }
  if (req.method !== 'POST') return send(res,405,{ok:false,error:'method_not_allowed'});
  if (!/^application\/json(?:\s*;|$)/i.test(req.headers['content-type'] || '')) {
    return send(res,400,{ok:false,error:'invalid_content_type'});
  }
  if (Number(req.headers['content-length']) > maxBytes) return send(res,413,{ok:false,error:'too_large'});
  let record;
  try {
    record = await readBody(req);
  } catch {
    return send(res,400,{ok:false,error:'invalid_json'});
  }
  if (record === null) return send(res,413,{ok:false,error:'too_large'});
  if (record?.action === 'boarding_card') {
    const submissionId = typeof record.submission_id === 'string' ? record.submission_id.trim() : '';
    const name = typeof record.name === 'string' ? record.name.trim() : '';
    const problem = typeof record.problem === 'string' ? record.problem.trim() : '';
    const recordId = typeof record.record_id === 'string' ? record.record_id.trim() : '';
    const pngBuffer = decodePngDataUrl(record.image_data_url);
    if (!submissionPattern.test(submissionId) || !name || name.length > 100 || problem.length > 2000 || pngBuffer === false) {
      return send(res,422,{ok:false,error:'invalid_boarding_card'});
    }
    try {
      const {recordId:id,imageSaved} = await updateBoardingCard({
        submission_id:submissionId,record_id:recordId,name,problem,pngBuffer
      });
      return send(res,200,{ok:true,submission_id:submissionId,record_id:id,image_saved:imageSaved});
    } catch (error) {
      if (error.message === 'feishu_record_not_found') {
        return send(res,404,{ok:false,error:'record_not_found'});
      }
      const code = /^(missing_config|feishu_(?:auth|fields|field_create|upload|update)_(?:\d+|unavailable))$/.test(error.message)
        ? error.message : 'feishu_unavailable';
      console.warn('[closed-loop:boarding]',submissionId,code);
      return send(res,502,{ok:false,error:'storage_unavailable'});
    }
  }
  const clientToken = typeof record?.submission_id === 'string' && record.submission_id.match(submissionPattern)?.[1];
  if (!clientToken || !Number.isFinite(Date.parse(record.timestamp))
    || !object(record.answers) || !object(record.answer_labels) || !object(record.computed)
    || typeof record.computed.calibrated_stage !== 'string' || typeof record.computed.priority_problem !== 'string'
    || !/^closed-loop-v\d+$/.test(record.frontend_version)) {
    return send(res,422,{ok:false,error:'invalid_submission'});
  }
  try {
    const id = await saveRecord({[fieldName]:formatRecord(record),...structuredFields(record)},clientToken);
    return send(res,200,{ok:true,submission_id:record.submission_id,record_id:id});
  } catch (error) {
    const code = /^(missing_config|feishu_(?:auth|write)_(?:\d+|unavailable))$/.test(error.message) ? error.message : 'feishu_unavailable';
    console.warn('[closed-loop]',record.submission_id,code);
    return send(res,502,{ok:false,error:'storage_unavailable'});
  }
};
