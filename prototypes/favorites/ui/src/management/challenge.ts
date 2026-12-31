import type { Identity } from './model'

// Only the calling tab owns this transient handle. Never place it in a URL or browser history.
export type LoginState =
  | {status:'starting'|'scanned'|'verified'|'checking'|'untrusted'|'cancelling'|'cancelled'}
  | {status:'expired';account?:string}
  | {status:'active';account:string}
  | {status:'waiting';qr:string}
  | {status:'error';code:string;retry:boolean}

type Request=(action:string,data:{id?:string;switch?:boolean})=>Promise<object>
type Attempt={switching:boolean;id?:string;polling?:boolean;scanned?:boolean;cancelling?:boolean;expired?:boolean}

export function challenge(request:Request,show:(state:LoginState)=>void,initial?:Identity){
  let current:Attempt|undefined
  function failure(error:unknown,polling=false){
    const code=error instanceof Error && /^[A-Z][A-Z_]*$/.test(error.message)?error.message:'NETWORK_ERROR'
    const retry=polling && ['NETWORK_ERROR','NETWORK_TIMEOUT','SESSION_BUSY'].includes(code)
    if(!retry)current=undefined
    show({status:'error',code,retry})
  }

  // The service may have completed login while the browser was suspended.
  // An expired switch request alone is never evidence that the account changed.
  async function recover(attempt:Attempt){
    attempt.expired=true
    show({status:'checking'})
    const next=await request('auth.status',{}) as Identity
    if(current!==attempt||attempt.cancelling)return
    current=undefined
    if(attempt.switching&&!next.trusted)return show({status:'untrusted'})
    if(!next.trusted||!next.logged_in||!next.account_id)return show({status:'expired'})
    if(!attempt.switching)return show({status:'verified'})
    const same=initial?.account_id===next.account_id && initial.session_id===next.session_id
    show({status:same?'expired':'active',account:next.account_id})
  }

  async function poll(){
    const attempt=current
    if(!attempt?.id || attempt.polling || attempt.cancelling)return
    attempt.polling=true
    try{
      if(attempt.expired){await recover(attempt);return}
      const result=await request('auth.poll',{id:attempt.id}) as {status:string;qr?:string}
      if(current!==attempt||attempt.cancelling)return
      const {status,qr}=result
      if(status==='waiting' && !attempt.scanned && qr && /^data:image\/png;base64,[a-zA-Z0-9+/]+=*$/.test(qr)){
        show({status,qr})
      }else if(status==='scanned'){
        attempt.scanned=true
        show({status})
      }else if(status==='expired'){
        await recover(attempt)
      }else if(status==='verified' || status==='cancelled'){
        current=undefined
        show({status})
      }else failure(new Error('BAD_RESPONSE'))
    }catch(e){
      if(current===attempt&&!attempt.cancelling)failure(e,true)
    }finally{attempt.polling=false}
  }

  async function start(switchAccount:boolean){
    // auth.start replaces the previous challenge on the server. Late polls cannot bind this page.
    const attempt:Attempt={switching:switchAccount}
    current=attempt
    show({status:'starting'})
    try{
      const {id}=await request('auth.start',switchAccount?{switch:true}:{}) as {id:string}
      if(!id)throw new Error('BAD_RESPONSE')
      if(current!==attempt){
        await request('auth.cancel',{id})
        return
      }
      attempt.id=id
      await poll()
    }catch(e){if(current===attempt)failure(e)}
  }

  async function cancel(){
    const attempt=current
    if(attempt?.id&&!attempt.expired){
      attempt.cancelling=true
      show({status:'cancelling'})
      await request('auth.cancel',{id:attempt.id})
      if(attempt!==current)return
    }
    current=undefined
    show({status:'cancelled'})
  }

  return {poll,start,cancel}
}
