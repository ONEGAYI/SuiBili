import test from 'node:test'
import assert from 'node:assert/strict'
import {
  byDestination, editOptions, impact, restored, reviewReply, revisionPreview, saveInOrder, suggested, webBridge,
  type Row, type VideoRow, type State,
} from './src/approvalModel.ts'
import { change } from './src/selection.ts'

const folder = (id:number)=>({id:String(id),name:'同名收藏夹',visibility:'私密'})
const video:VideoRow={
  action:'move',bvid:'BV0000000000',title:'测试',uploader:'作者',invalid:null,reason:'建议',
  source:folder(3),target:folder(10),
}
const deleted:Row={
  action:'delete_folder',source:folder(3),count:7,newTitle:null,
  invalidCount:1,unlistedCount:0,reason:'已整理完毕',
}
const selected=(...ids:number[])=>new Set(ids.map(String))

test('200 行、12 个同名去向按动作和夹号分组；按原行编辑、跨组排除和恢复',()=>{
  const rows:Row[]=Array.from({length:200},(_,i)=>({...video,bvid:'BV'+String(i).padStart(10,'0'),target:folder(10+i%12)}))
  rows[1]={...video,source:folder(4),target:folder(11)}
  rows[12]={...rows[12],stale:'已过时'}
  const groups=byDestination(rows)
  assert.equal(groups.size,12)
  assert.equal(groups.get('move-10')?.length,17)
  const a=groups.get('move-10')!.filter(i=>!rows[i].stale).map(String)
  const b=groups.get('move-11')!.map(String)
  const picked=change(change(change(new Set(),a,'all'),b,'all'),['24'],'clear')
  assert.equal(picked.size,32)
  assert.ok(picked.has('0') && picked.has('1') && !picked.has('12') && !picked.has('24'))
  rows[1]={...video,action:'copy',source:folder(4),target:folder(22)}
  assert.deepEqual(byDestination(rows).get('copy-22'),[1])
  assert.equal(byDestination(rows).get('move-11')?.length,16)
  assert.deepEqual(restored(rows,[12,0,1,200,-1]),selected(0,1))
  assert.deepEqual(restored(rows,undefined),new Set())
})

test('调整不能转成删除，排除来源、待删夹、同一 BV 的重复目标；加入只能改去向',()=>{
  const rows:Row[]=[video,{...video,action:'copy',source:folder(4),target:folder(11)},
    {...video,action:'add',source:null,bvid:'BV0000000001'}, {...deleted,source:folder(5)},
    {...video,bvid:'BV0000000002',action:'remove',target:null},
    {...video,bvid:'BV0000000003',stale:'失效'}]
  const targets=[3,5,10,11,12].map(n=>({id:String(n),title:'夹 '+n,visibility:'公开'}))
  const options=editOptions(rows,[0],targets)
  assert.deepEqual(options.targets.map(t=>t.id),['10','12'])
  assert.deepEqual(options.methods,['move','copy'])
  assert.deepEqual(editOptions(rows,[0,1],targets).targets,[])
  assert.deepEqual(editOptions(rows,[0,2],targets).methods,[])
  assert.deepEqual(editOptions(rows,[2],targets).methods,[])
  assert.deepEqual(editOptions(rows,[3,4,5],targets).indices,[])
})

test('超过安全整数范围的相邻夹号在调整预览、原建议、实际去向及 Web 请求中不合并',async()=>{
  const low='9007199254740992',high='9007199254740993'
  const targets=[low,high].map(id=>({id,title:'同名夹',visibility:'私密'}))
  const row:VideoRow={...video,target:{...folder(10),id:low},original:{action:'move',source:'3',target:low}}
  const preview=revisionPreview([row],targets,null,high)
  assert.equal(preview.target,high)
  assert.equal(preview.next?.id,high)
  assert.equal(preview.changed,1)
  assert.equal(suggested(row,targets),null)
  const revised={...row,target:{...row.target!,id:high}}
  assert.equal(suggested(revised,targets),'移动到 同名夹（私密 · '+low+'）')
  assert.equal(revisionPreview([revised],targets,null,high).changed,0)
  assert.equal(byDestination([row,revised]).size,2)
  const bridge=webBridge('plan',async<T>(action:string,data:object={})=>{
    if(action==='review.open')return {status:'pending',review_id:'first',rows:[row]} as T
    assert.equal(action,'review.revise')
    assert.deepEqual(JSON.parse(JSON.stringify(data)),{review_id:'first',indices:[0],target:high})
    return {status:'pending',review_id:'second',rows:[revised]} as T
  })
  await bridge.proposal()
  const result=await bridge.revise!([0],null,preview.target)
  assert.equal((result.rows![0] as VideoRow).target?.id,high)
})

test('删夹逐夹显示完整影响，复制、未勾选和过时项不扣减，筛选不影响范围',()=>{
  const rows:Row[]=[deleted,{...deleted,source:folder(4),count:2},video,
    {...video,bvid:'BV0000000001',action:'copy'}, {...video,bvid:'BV0000000002',action:'remove',target:null},
    {...video,action:'cleanup',bvid:'BV0000000003',source:folder(4),target:null},
    {...video,bvid:'BV0000000004'}, {...video,bvid:'BV0000000005',stale:'不可执行'}]
  const risk=impact(rows,selected(0,1,2,3,4,5,7))
  assert.deepEqual(risk.deletions.map(({index,remaining})=>[index,remaining]),[[0,5],[1,1]])
  assert.equal(risk.removals,2)
  assert.deepEqual(risk.indices,[0,1,2,3,4,5])
  assert.equal(impact(rows,selected(0,3)).deletions[0].remaining,7)
})

test('保存按修订串行；失败后不再用旧窗口覆盖现有选择',async()=>{
  const seen:number[]=[]
  let finish!:(ok:boolean)=>void
  const save=saveInOrder(async(_,n)=>{
    seen.push(n)
    if(n===8)return await new Promise<boolean>(resolve=>{finish=resolve})
    return false
  },7)
  const first=save([0])
  await Promise.resolve()
  const second=save([1,2])
  await Promise.resolve()
  assert.deepEqual(seen,[8])
  finish(true)
  assert.ok(await first)
  assert.equal(await second,false)
  assert.equal(await save([3]),false)
  assert.deepEqual(seen,[8,9])
})

test('Web 桥在修订后替换快照；确认绑定逐夹下标，失联后只回查不补发',async()=>{
  const calls:[string,object][]=[]
  const bridge=webBridge('plan-id',async <T>(action:string,data:object={})=>{
    calls.push([action,data])
    if(action==='review.open')return {status:'pending',review_id:'old'} as T
    if(action==='review.select')return {ok:true,review_id:'saved'} as T
    if(action==='review.revise')return {status:'pending',review_id:'new'} as T
    if(action==='review.execute')throw new Error('NETWORK')
    if(action==='review.status')return {status:'running'} as T
    throw new Error('unexpected')
  })
  const proposal:State=await bridge.proposal()
  assert.equal(proposal.status,'pending')
  assert.ok(await bridge.save_selection([0,2],4))
  await bridge.revise!([0],'copy','12')
  await assert.rejects(bridge.execute!([0,2],[2]))
  assert.equal((await bridge.status!()).status,'running')
  assert.deepEqual(calls,[
    ['review.open',{id:'plan-id'}],
    ['review.select',{review_id:'old',indices:[0,2],serial:4}],
    ['review.revise',{review_id:'saved',indices:[0],action:'copy',target:'12'}],
    ['review.execute',{review_id:'new',indices:[0,2],confirmed_deletions:[2]}],
    ['review.status',{review_id:'new'}],
  ])
})

test('未轮换的快照不得标为已保存；不确定结果只按原单核实',async()=>{
  const calls:[string,object][]=[]
  const bridge=webBridge('full-plan-id',async <T>(action:string,data:object={})=>{
    calls.push([action,data])
    if(action==='review.open')return {status:'pending',review_id:'old'} as T
    if(action==='review.select')return {ok:true,review_id:'old'} as T
    if(action==='review.reconcile')return {status:'partial',results:['copied']} as T
    throw new Error('unexpected')
  })
  await bridge.proposal()
  assert.equal(await bridge.save_selection([1],1),false)
  assert.deepEqual(await bridge.reconcile!(),{status:'partial',results:['copied']})
  assert.deepEqual(calls.at(-1),['review.reconcile',{id:'full-plan-id'}])
})

test('确认请求未送达：原单回查仍待审，重新核对只开原单，不重发确认',async()=>{
  const id='1234567890abcdef1234567890abcdef'
  const calls:[string,object][]=[]
  let opened=0
  const bridge=webBridge(id,async<T>(action:string,data:object={})=>{
    calls.push([action,data])
    if(action==='review.open')return {id,status:'pending',review_id:'window-'+(++opened),rows:[video],
      selected:[0],interactive:true} as T
    if(action==='review.execute')throw new Error('NETWORK_ERROR')
    if(action==='review.status')return {id,status:'pending',results:['not_sent']} as T
    throw new Error('unexpected')
  })
  await bridge.proposal()
  await assert.rejects(bridge.execute!([0],[]),/NETWORK_ERROR/)
  const status=reviewReply('status',await bridge.status!())
  assert.deepEqual(status,{id,status:'awaiting_review',canReload:true})
  assert.equal(calls.length,3)
  const reopened=reviewReply('open',await bridge.proposal())
  assert.equal(reopened?.review_id,'window-2')
  assert.deepEqual(reopened?.selected,[0])
  assert.deepEqual(calls,[
    ['review.open',{id}],
    ['review.execute',{review_id:'window-1',indices:[0],confirmed_deletions:[]}],
    ['review.status',{review_id:'window-1'}],
    ['review.open',{id}],
  ])
})

test('待审摘要不能代替核对快照；原生取消保留草稿，受理和预检结果照常交付',()=>{
  const draft={id:'plan',status:'pending',rows:[video],interactive:false,selected:[0]}
  assert.equal(reviewReply('open',draft),draft)
  assert.equal(reviewReply('decision',{status:'pending'}),undefined)
  assert.deepEqual(reviewReply('status',draft),{id:'plan',status:'awaiting_review',canReload:true})
  for(const result of [
    {status:'running',results:['not_sent']},
    {status:'applied',results:['applied']},
    {status:'blocked',code:'RATE_LIMITED',canReload:true},
    {status:'uncertain',results:['uncertain']},
  ])assert.equal(reviewReply('status',result),result)
})
