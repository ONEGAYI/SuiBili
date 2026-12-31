import test from 'node:test'
import assert from 'node:assert/strict'
import { challenge, type LoginState } from './src/management/challenge.ts'
import {
  grantList, changeScope, restriction, pendingReview, needsCheck, describeChange, matchReview,
  matchVideos, settingsPayload, type Client, type Proposal, type Settings
} from './src/management/model.ts'

const png='data:image/png;base64,AAAA'
test('扫码后隐藏图像，切回同一次挑战；验证成功不再请求或保留图片', async()=>{
  const actions:string[]=[]
  const states:LoginState[]=[]
  const run=challenge(async(action,data)=>{
    actions.push(action)
    if(action==='auth.start'){assert.deepEqual(data,{});return {id:'a'}}
    assert.deepEqual(data,{id:'a'})
    const status=['','','waiting','scanned','verified'][actions.length]
    return {status,qr:png}
  },s=>states.push(s))
  await run.start(false)
  assert.deepEqual(states.at(-1),{status:'waiting',qr:png})
  await run.poll()
  assert.deepEqual(states.at(-1),{status:'scanned'})
  await run.poll()
  await run.poll()
  assert.deepEqual(states.at(-1),{status:'verified'})
  assert.deepEqual(actions,['auth.start','auth.poll','auth.poll','auth.poll'])
})

test('显式换号、取消与迟到结果隔离，连续请求合并',async()=>{
  const states:LoginState[]=[]
  let finish!:(data:object)=>void
  let polls=0,cancels=0
  const run=challenge(async(action,data)=>{
    if(action==='auth.start'){assert.deepEqual(data,{switch:true});return {id:'a'}}
    assert.deepEqual(data,{id:'a'})
    if(action==='auth.cancel'){cancels++;return {ok:true}}
    polls++
    return new Promise(resolve=>{finish=resolve})
  },s=>states.push(s))
  const pending=run.start(true)
  await Promise.resolve()
  const duplicate=run.poll()
  await run.cancel()
  finish({status:'verified'})
  await Promise.all([pending,duplicate])
  assert.equal(polls,1)
  assert.equal(cancels,1)
  assert.deepEqual(states.at(-1),{status:'cancelled'})
})

test('换码不采用旧挑战的迟到结果，过期后不自动重开',async()=>{
  const states:LoginState[]=[]
  const actions:string[]=[]
  let unblock!:(data:object)=>void
  let n=0
  const run=challenge(async(action,data)=>{
    actions.push(action)
    if(action==='auth.start')return {id:String(++n)}
    if(action==='auth.cancel')return {ok:true}
    if(action==='auth.status')return {trusted:false,logged_in:false}
    if(data.id==='1')return new Promise(resolve=>{unblock=resolve})
    return {status:'expired'}
  },s=>states.push(s))
  const old=run.start(false)
  await Promise.resolve()
  await run.start(false)
  unblock({status:'verified'})
  await old
  await run.poll()
  assert.deepEqual(states.at(-1),{status:'expired'})
  assert.equal(actions.filter(a=>a==='auth.start').length,2)
  assert.equal(actions.filter(a=>a==='auth.poll').length,2)
  assert.equal(actions.filter(a=>a==='auth.status').length,1)
})

const online={trusted:true,logged_in:true,account_id:'123',session_id:'old'}
test('切回时挑战虽已过期，仍会回查当前登录；换号不把原会话误报成成功',async()=>{
  const cases:[boolean,object,LoginState][]=[
    [false,online,{status:'verified'}],
    [false,{trusted:false,logged_in:false},{status:'expired'}],
    [false,{trusted:true,logged_in:false},{status:'expired'}],
    [true,online,{status:'expired',account:'123'}],
    [true,{...online,session_id:'new'},{status:'active',account:'123'}],
    [true,{...online,account_id:'456',session_id:'new'},{status:'active',account:'456'}],
    [true,{trusted:false,logged_in:false},{status:'untrusted'}],
  ]
  for(const [switching,identity,expected] of cases){
    const actions:string[]=[]
    const states:LoginState[]=[]
    const run=challenge(async(action,data)=>{
      actions.push(action)
      if(action==='auth.start')return {id:'late'}
      if(action==='auth.poll')return {status:'expired'}
      assert.deepEqual(data,{})
      return identity
    },s=>states.push(s),switching?online:undefined)
    await run.start(switching)
    await run.poll()
    assert.deepEqual(states.at(-1),expected)
    assert.deepEqual(actions,['auth.start','auth.poll','auth.status'])
  }
})

test('过期回查失败可只重查身份；取消后迟到的登录状态不能接管页面',async()=>{
  const actions:string[]=[]
  const states:LoginState[]=[]
  let resolve!:(value:object)=>void
  const run=challenge(async action=>{
    actions.push(action)
    if(action==='auth.start')return {id:'late'}
    if(action==='auth.poll')return {status:'expired'}
    if(action==='auth.cancel')return {ok:true}
    if(!states.some(s=>s.status==='error'))throw new Error('NETWORK_ERROR')
    return new Promise(done=>{resolve=done})
  },s=>states.push(s))
  await run.start(false)
  assert.deepEqual(states.at(-1),{status:'error',code:'NETWORK_ERROR',retry:true})
  const pending=run.poll()
  await run.cancel()
  resolve(online)
  await pending
  assert.deepEqual(states.at(-1),{status:'cancelled'})
  assert.equal(actions.filter(a=>a==='auth.status').length,2)
  assert.equal(actions.filter(a=>a==='auth.poll').length,1)
})

test('取消请求未确认时隐藏二维码并允许重试取消，不报告已取消',async()=>{
  const states:LoginState[]=[]
  let cancelled=0
  const run=challenge(async(action,data)=>{
    if(action==='auth.start')return {id:'pending'}
    assert.equal(data.id,'pending')
    if(action==='auth.poll')return {status:'waiting',qr:png}
    if(!cancelled++)throw new Error('NETWORK_ERROR')
    return {ok:true}
  },s=>states.push(s))
  await run.start(false)
  await assert.rejects(run.cancel(),/NETWORK_ERROR/)
  assert.deepEqual(states.at(-1),{status:'cancelling'})
  await run.cancel()
  assert.equal(cancelled,2)
  assert.deepEqual(states.at(-1),{status:'cancelled'})
})

test('失去网页连接后仅继续查询原号，拒绝非本地二维码',async()=>{
  let poll=0,started=0
  const states:LoginState[]=[]
  const run=challenge(async(action,data)=>{
    if(action==='auth.start'){started++;return {id:'once'}}
    assert.equal(data.id,'once')
    if(!poll++)throw new TypeError('不应展示的原始错误')
    return {status:'waiting',qr:'https://example.invalid/qr.png'}
  },s=>states.push(s))
  await run.start(false)
  assert.deepEqual(states.at(-1),{status:'error',code:'NETWORK_ERROR',retry:true})
  await run.poll()
  assert.equal(started,1)
  assert.deepEqual(states.at(-1),{status:'error',code:'BAD_RESPONSE',retry:false})
})

const client:Client={id:'client123',name:'助手',registered:true,grants:['history','favorites','favorites_private','favorite_proposals'],effective:['history','favorites','favorite_proposals'],restricted:['favorites_private'],source:'management'}
test('硬限制不上传，移除读取收藏同时收回关联权限，不自动授权私密',()=>{
  assert.deepEqual(grantList(client),['history','favorites','favorite_proposals'])
  const reduced=changeScope(client.grants,'favorites',false)
  assert.deepEqual(reduced,['history'])
  assert.deepEqual(changeScope(reduced,'favorites',true),['history','favorites'])
  assert.match(restriction(client,'favorites_private',[]),/宿主/)
  assert.match(restriction(client,'favorite_proposals',reduced),/读取公开收藏/)
  assert.equal(restriction(client,'favorite_proposals',client.grants),'')
  assert.equal(client.grants.length,4)
})

test('四份没有核实依据的旧回执不占待办，也不提供反复核实入口',()=>{
  const receipts:Proposal[]=Array.from({length:15},(_,i)=>({
    id:String(i+1).padStart(32,'0'),created_at:0,items:[],
    status:i<3?'uncertain':i===3?'partial':'applied',results:[i<4?'uncertain':'applied'],
  }))
  assert.equal(receipts.filter(pendingReview).length,0)
  assert.equal(receipts.filter(needsCheck).length,0)
  assert.ok(matchReview(receipts[0],receipts[0].id))
  assert.ok(matchReview(receipts[0],'结果未知'))
  assert.equal(matchReview(receipts[0],'待核实'),false)
})

const record:Proposal={id:'abcdefgh-1234',status:'partial',client:'同名终端-X',created_at:1735689600,results:['copied','uncertain'],items:[
  {action:'move',source:'1',target:'2',bvid:'BV1',reason:'整理课件',original:{action:'copy',source:'1',target:'3'}},
  {action:'delete_folder',source:'4'},
]}
test('是否可核实由原单执行记录决定，不能按时间、来源或显示明细猜测',()=>{
  const legacy:Proposal={...record,reconciliation:'unavailable'}
  const recoverable:Proposal={...record,client:undefined,created_at:0,reconciliation:'available'}
  assert.equal(pendingReview(legacy),false)
  assert.equal(needsCheck(legacy),false)
  assert.equal(needsCheck(recoverable),true)
  assert.equal(pendingReview(recoverable),true)
  assert.equal(pendingReview({...legacy,status:'running'}),true)
  assert.equal(pendingReview({...legacy,status:'pending'}),true)
})

test('按完整编号、来源和内容找回原单；复制与原定移动、未定项分别表述',()=>{
  for(const query of ['abcdefgh-1234','终端-x','整理课件','BV1','删除收藏夹','3'])assert.ok(matchReview(record,query))
  assert.equal(matchReview(record,'未匹配'),false)
  assert.match(describeChange(record.items[0],'copied'),/复制/)
  assert.doesNotMatch(describeChange(record.items[0],'copied'),/移动/)
  assert.equal(needsCheck(record),true)
  assert.equal(pendingReview(record),true)
  assert.equal(pendingReview({...record,status:'running',results:['uncertain']}),true)
  assert.equal(needsCheck({...record,status:'running'}),false)
  assert.equal(pendingReview({...record,results:['copied','applied']}),false)
  assert.equal(pendingReview({...record,status:'pending',results:[]}),true)
})

test('历史中同名大夹号按原建议和实际去向分别显示及检索',()=>{
  const low='9007199254740992',high='9007199254740993'
  const original={action:'move',source:'3',target:low,target_name:'同名夹'}
  const item={...original,action:'copy',target:high,original}
  assert.equal(describeChange(original),'移动 · #3 → 同名夹（#'+low+'）')
  assert.equal(describeChange(item),'复制 · #3 → 同名夹（#'+high+'）')
  const proposal={...record,items:[item]}
  assert.ok(matchReview(proposal,high)&&matchReview(proposal,low))
  assert.equal(matchReview({...proposal,items:[original]},high),false)
})

test('已读视频按来源夹区分同 BV，按标志而不是标题筛选失效',()=>{
  const rows=[
    {bvid:'BV1',title:'已失效视频',uploader:'作者',invalid_candidate:false,folder:'甲'},
    {bvid:'BV1',title:'已失效视频',uploader:'作者',invalid_candidate:true,folder:'乙'}
  ]
  assert.deepEqual(matchVideos(rows,' bv1 ',true),[rows[1]])
  assert.deepEqual(matchVideos(rows,'作者',false),rows)
  assert.deepEqual(matchVideos(rows,'甲',false),[rows[0]])
  assert.deepEqual(matchVideos(rows,'失效',false),rows)
})

test('仅提交可编辑配置和读取时的修订号，不发送注册服务列表或运行状态',()=>{
  const config:Settings={
    version:'1',session_store:'windows_dpapi',mode:'web',port:19000,active_port:18765,revision:'r1',
    asr:{enabled:false,default:'local',trigger:'when_no_subtitles',providers:['local']},media:{count:12}
  }
  assert.deepEqual(settingsPayload(config),{mode:'web',port:19000,revision:'r1',media:{count:12},asr:{enabled:false,default:'local',trigger:'when_no_subtitles'}})
})
