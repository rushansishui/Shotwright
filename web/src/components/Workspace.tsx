import { useEffect, useState } from "react";
import { api, request, renderUrl } from "../api";
import { useI18n } from "../i18n";
import "./Workspace.css";

type Asset = { project_id: string; asset_id: string; title: string; source: string; path: string;
  present: number; copies: number; kind: string; bytes: number | null; metadata: string };
type RenderJob = { created:number; finished:number|null; error:string|null; render_id:string|null; duration:number|null; id:string; project_id:string; title:string; progress:number; state:string; message:string; allow_paid:number; cancel_requested:number };
type Remote = { kind:string; id:string; project_id:string; shot_id:string; provider:string; remote_id:string; state:string };
type Amount = { currency:string; net_micros:number; estimated_micros:number; refunds_micros:number; project_id:string; model:string; provider:string; day:string };
type Call = { input_tokens:number|null;output_tokens:number|null;provider:string;model:string;state:string;calls:number;latency_ms:number|null;images:number;seconds:number|null };
type Entry = { event_key:string; provider:string; project_id:string;currency:string; created:number;estimate:number;confirmed:number|null;refund:number };
type Report = { totals:Amount[]; models:Amount[]; projects:Amount[]; daily:Amount[];monthly:Amount[]; calls:Call[];entries:Entry[] };
type Jobs = { generation:(Remote & {kind:string;title:string;created:number;updated:number})[]; items:RenderJob[]; pending:Remote[] };
import { ProjectManager } from "./ProjectManager";
type Tab = "manage" | "jobs" | "assets" | "costs" | "system";

const money = (n:number,currency:string) => currency+" "+(n/1e6).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:6});
const date = (n:number) => new Date(n*1000).toLocaleString();

type Diagnostics = {
  version: string;
  checked_at: string;
  ffmpeg_found: boolean;
  ffprobe_found: boolean;
  free_mib: number | null;
  database_mode: string;
  database_readable: boolean | null;
};

function SystemDiagnostics() {
  const {lang} = useI18n();
  const t = (zh:string, en:string) => lang === "zh" ? zh : en;
  const [report, setReport] = useState<Diagnostics>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function check() {
    setPending(true);
    setFailed(false);
    setReport(undefined);
    try {
      setReport(await request<Diagnostics>("/diagnostics"));
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  }

  const found = (ok:boolean) => ok ? t("已找到","Found") : t("未找到，请检查安装路径","Missing. Check the installation path.");
  return <section className="card">
    <div className="ws-row">
      <strong>{t("系统诊断","System diagnostics")}</strong>
      <button className="btn small" disabled={pending} onClick={check}>
        {pending ? t("检查中…","Checking…") : t("检查环境","Check environment")}
      </button>
    </div>
    {failed && <p role="alert">{t("检查失败，请确认服务正在运行后重试。","Check that the server is running and try again.")}</p>}
    {report && <div role="status">
      <small>Shotwright {report.version} · {new Date(report.checked_at).toLocaleString()}</small>
      <p>FFmpeg · {found(report.ffmpeg_found)} ｜ FFprobe · {found(report.ffprobe_found)}</p>
      <p>SQLite ({report.database_mode}) · {report.database_readable === null ? t("未启用","Disabled")
        : report.database_readable ? t("可读取","Readable") : t("无法读取，请检查工作区和数据库版本","Cannot read. Check workspace and schema version.")}</p>
      <p>{t("工作区磁盘可用空间","Free disk space")} · {report.free_mib === null ? t("未知","Unknown") : report.free_mib.toLocaleString()+" MiB"}</p>
      <a download="shotwright-diagnostics.json" href={"data:application/json;charset=utf-8,"+encodeURIComponent(JSON.stringify(report,null,2))}>
        {t("下载诊断报告（不含路径、密钥和项目内容）","Download report without paths, keys or project data")}
      </a>
    </div>}
  </section>;
}

export function Workspace() {
  const {lang}=useI18n();
  const l=(zh:string,en:string)=>lang==="zh"?zh:en;
  const [tab,setTab]=useState<Tab>("jobs");
  const [filter,setFilter]=useState("");
  const [search,setSearch]=useState("");
  const [preview,setPreview]=useState("");
  const [generation,setGeneration]=useState(false);
  const [retrying,setRetrying]=useState("");
  const [jobs,setJobs]=useState<Jobs>();
  const [assets,setAssets]=useState<Asset[]>([]);
  const [report,setReport]=useState<Report>();
  const [q,setQ]=useState("");
  const [kind,setKind]=useState("");
  const [status,setStatus]=useState("");
  const [page,setPage]=useState(0);
  const [more,setMore]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [history,setHistory]=useState<{id:string;events:{state:string;at:number;message:string}[];attempts:unknown[]}>();
  const names={manage:l("项目管理","Projects"),jobs:l("任务中心","Jobs"),assets:l("素材中心","Assets"),costs:l("费用分析","Costs"),system:l("系统管理","System")};

  useEffect(()=>{
    let active=true;
    let timer:number;
    async function load(){
      setError("");
      if(tab==="manage"||tab==="system"){setBusy(false);return;}
      setBusy(true);
      try {
        if(tab==="jobs"){
          const data=await request<Jobs>("/workspace/jobs");
          if(active){
            setJobs(data);
            timer=window.setTimeout(load, data.pending.length || data.items.some(j=>["queued","running"].includes(j.state))?2000:10000);
          }
        }else if(tab==="assets"){
          const params=new URLSearchParams({q,kind,status,offset:String(page*36)});
          const data=await request<{items:Asset[];has_more:boolean}>("/workspace/assets?"+params);
          if(active){setAssets(data.items);setMore(data.has_more);}
        }else{
          const data=await request<Report>("/workspace/costs");
          if(active)setReport(data);
        }
      }catch(e){
        if(active){
          setError((e as Error).message);
          if(tab==="jobs")timer=window.setTimeout(load,10000);
        }
      }
      finally{if(active)setBusy(false);}
    }
    timer=window.setTimeout(load,tab==="assets" && q?200:0);
    return ()=>{active=false;window.clearTimeout(timer);};
  },[tab,refresh,q,kind,status,page]);

  const [retrieving,setRetrieving]=useState("");
  const [recoveryNotice,setRecoveryNotice]=useState("");
  async function retrieve(id:string){
    setRetrieving(id);
    setRecoveryNotice("");
    try{
      const result=await request<{state:string}>("/workspace/requests/"+id+"/resume",{method:"POST"});
      setRecoveryNotice(result.state==="completed"?l("已取回视频，请在镜头候选中查看。","Video retrieved. Check the shot candidates."):l("供应商确认任务失败。","The provider confirmed failure."));
      setRefresh(x=>x+1);
    }catch(e){setRecoveryNotice((e as Error).message);}
    finally{setRetrieving("");}
  }
  async function act(p:Promise<unknown>){
    try{await p;setRefresh(x=>x+1);}catch(e){setError((e as Error).message);}
  }
  function settle(e:Entry){
    const amount=window.prompt(l("供应商已确认金额，单位为","Confirmed amount in")+" "+e.currency,String((e.confirmed??e.estimate)/1e6));
    if(amount===null)return;
    const refund=window.prompt(l("累计退款金额","Total refund"),String(e.refund/1e6));
    if(refund===null)return;
    if(![amount,refund].every(x=>/^\d+(\.\d{1,6})?$/.test(x))||Number(refund)>Number(amount)){
      setError(l("请核对金额与退款，最多六位小数。","Check amounts and refund (up to six decimals)."));return;
    }
    void act(request("/workspace/costs/"+encodeURIComponent(e.event_key),{method:"PUT",body:JSON.stringify({
      confirmed_micros:Math.round(Number(amount)*1e6),refund_micros:Math.round(Number(refund)*1e6)})}));
  }
  const label=(value:string)=>lang==="zh"?({
    running:"渲染中",queued:"排队中",failed:"失败",cancelled:"已取消",done:"完成",completed:"已完成",unknown:"待核对",accepted:"已受理",submitting:"提交中"
  } as Record<string,string>)[value]??value:value;
  const all = generation ? jobs?.generation??[] : jobs?.items??[];
  const states = generation ? ["","submitting","accepted","completed","failed","unknown"] : ["","running","queued","done","failed","cancelled"];
  const term=search.trim().toLowerCase();
  const matches=(j:RenderJob|NonNullable<Jobs["generation"]>[number])=>
    (!filter||j.state===filter) && [j.title,j.id,j.project_id,...("provider" in j?[j.provider,j.shot_id,j.remote_id]:[])].join(" ").toLowerCase().includes(term);
  const visible=all.filter(matches);
  const elapsed=(seconds:number)=>{
    const n=Math.max(0,Math.round(seconds));
    return [Math.floor(n/3600),Math.floor(n/60)%60,n%60].map(x=>String(x).padStart(2,"0")).join(":");
  };
  const empty=<p className="muted">{l("暂无记录","No records yet")}</p>;
  return <main className="workspace">
    <div className="ws-row"><h1>{l("工作区","Workspace")}</h1>
      <a className="btn small ghost" href="#/studio">{l("商品母版与批次","Product masters and batches")}</a>
      <button className="btn small ghost" disabled={busy} onClick={()=>setRefresh(x=>x+1)}>{l("刷新","Refresh")}</button></div>
    <div className="ws-tabs">{(Object.keys(names) as Tab[]).map(t=><button key={t} className={"btn small "+(tab===t?"":"ghost")} aria-pressed={tab===t} onClick={()=>setTab(t)}>{names[t]}</button>)}</div>
    {tab==="system"&&<SystemCenter refresh={refresh}/>}
    {tab==="manage"&&<ProjectManager refresh={refresh}/>}
    {error&&<p role="alert">{error}</p>}
    {tab==="jobs"&&jobs&&<>
      {recoveryNotice&&<p role="status">{recoveryNotice}</p>}
      {jobs.pending.length>0&&<section className="card"><h2>{l("远程生成请求","Remote generation requests")}</h2>
        <p>{l("请先核对供应商记录。标记结果只更新本地记录，不会重新提交或发起扣费。","Check provider records before resolving. This only updates local status.")}</p>
        {jobs.pending.map(r=><div key={r.id} className="ws-row"><span>{r.provider} · {r.project_id} / {r.shot_id} · {r.remote_id||r.id} · {label(r.state)}</span>
          {r.state==="accepted"&&r.kind==="video_gen"&&r.remote_id&&<button className="btn small" disabled={!!retrieving} onClick={()=>void retrieve(r.id)}>
            {retrieving===r.id?l("取回中…","Retrieving…"):l("取回已有视频","Retrieve existing video")}</button>}
          {r.state==="unknown"&&(["failed","completed"] as const).map(outcome=><button className="btn small ghost" key={outcome} onClick={()=>{
            if(window.confirm(l("已向供应商核对，确认标记为","Verified with provider. Mark as")+" "+label(outcome)+"?"))
              void act(request("/workspace/requests/"+r.id+"/resolve?outcome="+outcome,{method:"POST"}));
          }}>{label(outcome)}</button>)}</div>)}</section>}
      <section className="card task-panel">
        <div className="ws-tabs">
          <h2>{l("任务概览","Task overview")}</h2>
          {[false,true].map(ai=><button key={String(ai)} className={"btn small "+(ai===generation?"":"ghost")} aria-pressed={ai===generation}
            onClick={()=>{setGeneration(ai);setFilter("");setSearch("");setPreview("");setHistory(undefined);}}>
            {ai?l("AI 生成","AI generation"):l("视频渲染","Video rendering")}
          </button>)}
          <small>{l("当前列表最多 200 条 · 自动刷新","Up to 200 records · Auto refresh")}</small>
        </div>
        <div className="task-stats">
          {states.map(state=><button key={state} data-state={state} aria-pressed={filter===state} onClick={()=>setFilter(state)}>
            <span>{state?label(state):l("全部","All")}</span>
            <strong>{state?all.filter(j=>j.state===state).length:all.length}</strong>
          </button>)}
        </div>
        <div className="ws-tabs">
          <input type="search" aria-label={l("搜索任务","Search tasks")} value={search} onChange={e=>setSearch(e.target.value)}
            placeholder={generation?l("搜索项目、任务 ID、镜头或供应商","Project, task, shot or provider"):l("搜索项目名称或任务 ID","Project name or task ID")}/>
          <small>{visible.length} / {all.length}</small>
          {(filter||search)&&<button className="btn small ghost" onClick={()=>{setFilter("");setSearch("");}}>{l("清空筛选","Clear filters")}</button>}
        </div>
        {!visible.length&&(all.length?<p className="muted">{l("没有符合条件的任务","No matching tasks")}</p>:empty)}
        {generation ? (jobs.generation??[]).filter(matches).map(r=><div key={r.id} className="ws-item">
          <div className="ws-row"><a href={"#/p/"+r.project_id}>{r.title||r.project_id}</a>
            <span>{r.kind==="image_gen"?l("AI 图片","AI image"):r.kind==="video_gen"?l("AI 视频","AI video"):r.kind} · {r.provider}</span>
            <span className="task-state" data-state={r.state}>{label(r.state)}</span>
          </div>
          <small>{date(r.created)} · {l("镜头","Shot")} {r.shot_id} · {r.remote_id||r.id}</small>
        </div>):jobs.items.filter(matches).map(j=>{
          const url=j.state==="done"&&j.render_id?renderUrl(j.project_id,j.render_id,"video.mp4"):"";
          return <div className="ws-item" key={j.id}>
          <div className="ws-row"><a href={"#/p/"+j.project_id}>{j.title||j.project_id}</a>
            <span className="task-state" data-state={j.state}>{label(j.state)}{j.state==="running"?" · "+Math.round(j.progress*100)+"%":""}</span>
            {url&&<>
              <button className="btn small ghost" onClick={()=>setPreview(preview===j.id?"":j.id)}>{preview===j.id?l("收起预览","Close preview"):l("预览","Preview")}</button>
              <a className="btn small ghost" download href={url}>{l("下载成片","Download")}</a>
            </>}
            <button className="btn small ghost" onClick={()=>history?.id===j.id?setHistory(undefined):void act(
              request<Omit<NonNullable<typeof history>,"id">>("/workspace/jobs/"+j.id).then(data=>setHistory({...data,id:j.id}))
            )}>{l("执行记录","Events")}</button>
            {["running","queued"].includes(j.state)&&<button className="btn small ghost" disabled={!!j.cancel_requested} onClick={()=>void act(api.cancel(j.id))}>{l("取消","Cancel")}</button>}
            {["failed","cancelled"].includes(j.state)&&!j.allow_paid&&<button className="btn small" disabled={!!retrying} onClick={()=>{setRetrying(j.id);void act(request("/workspace/jobs/"+j.id+"/retry",{method:"POST"})).finally(()=>setRetrying(""));}}>{l("重试","Retry")}</button>}
          </div><small>{date(j.created)} · {j.id}
            {(j.finished||["queued","running"].includes(j.state))&&<> · {l("总耗时","Elapsed")} {elapsed((j.finished??Date.now()/1000)-j.created)}</>}
            {j.duration!=null&&<> · {l("成片","Video")} {elapsed(j.duration)}</>}
          </small>
          {j.state!=="done"&&<p>{j.error||j.message}</p>}
          {url&&preview===j.id&&<video key={url} src={url} controls preload="metadata" onError={()=>setError(l("成片无法播放，请检查项目文件","Video unavailable. Check project files."))}/>}
          {j.state==="running"&&<progress max="1" value={j.progress}/>}
          {history?.id===j.id&&<div><p>{l("执行次数","Attempts")} {history.attempts.length}</p>{history.events.map((e,i)=><p key={i}>{date(e.at)} · {label(e.state)} · {e.message}</p>)}</div>}
        </div>})}</section>
    </>}
    {tab==="assets"&&<>
      <div className="ws-tabs">
        <input type="search" maxLength={512} placeholder={l("搜索项目、文件、来源","Search projects, files, sources")} value={q} onChange={e=>{setPage(0);setQ(e.target.value);}}/>
        <select aria-label={l("素材类型","Media kind")} value={kind} onChange={e=>{setPage(0);setKind(e.target.value);}}>
          <option value="">{l("全部类型","All types")}</option><option value="image">{l("图片","Images")}</option><option value="video">{l("视频","Video")}</option><option value="audio">{l("音频","Audio")}</option></select>
        <select aria-label={l("文件状态","File status")} value={status} onChange={e=>{setPage(0);setStatus(e.target.value);}}>
          <option value="">{l("全部文件","All files")}</option><option value="missing">{l("缺失","Missing")}</option><option value="duplicates">{l("重复内容","Duplicates")}</option></select>
      </div>
      {!busy&&!assets.length&&!error&&empty}
      <div className="ws-grid">{assets.map(a=>{
        const url="/api/v2/projects/"+a.project_id+"/assets/"+a.asset_id;
        return <article key={a.project_id+":"+a.asset_id} className="card">
          {!a.present?<strong>{l("文件缺失","Missing file")}</strong>:a.kind==="image"?<img loading="lazy" src={url} alt={a.title}/>:a.kind==="audio"?<audio preload="none" controls src={url}/>:<video controls preload="none" src={url}/>}
          <a href={"#/p/"+a.project_id}>{a.title}</a>
          <small>{a.source} · {a.bytes==null?"—":(a.bytes/1048576).toFixed(2)+" MB"} {a.copies>1?" · ×"+a.copies:""}</small>
          <small>{a.path}</small>
        </article>;
      })}</div>
      <div className="ws-tabs"><button className="btn small ghost" disabled={!page||busy} onClick={()=>setPage(page-1)}>{l("上一页","Previous")}</button>{page+1}<button className="btn small ghost" disabled={!more||busy} onClick={()=>setPage(page+1)}>{l("下一页","Next")}</button></div>
    </>}
    {tab==="costs"&&report&&<>
      <section className="card"><h2>{l("净费用","Net cost")}</h2>
        <p className="muted">{l("已核对金额优先，其余使用估算。历史累计余额不计入每日明细。","Confirmed amounts take priority. Daily totals exclude historic balances.")}</p>
        {!report.totals.length&&empty}
        {report.totals.map(r=><div className="ws-row" key={r.currency}><b>{money(r.net_micros,r.currency)}</b>
          <span>{l("其中估算","Estimated")} {money(r.estimated_micros,r.currency)}</span><span>{l("已退款","Refunded")} {money(r.refunds_micros,r.currency)}</span></div>)}
      </section>
      <div className="ws-grid">{(["projects","models","daily","monthly"] as const).map((key,i)=><section className="card" key={key}>
        <h2>{[l("项目","Projects"),l("模型","Models"),l("每日明细","Daily"),l("每月明细","Monthly")][i]}</h2>
        {report[key].map((r,j)=><div className="ws-row" key={j}><span>{r.project_id||r.model||r.day||l("历史余额","Legacy")}</span><b>{money(r.net_micros,r.currency)}</b></div>)}
      </section>)}</div>
      <section className="card"><h2>{l("模型调用","Model calls")}</h2>{!report.calls.length&&empty}
        {report.calls.map((r,i)=><div className="ws-row" key={i}><span>{r.provider} / {r.model}</span>
          <span>{label(r.state)} × {r.calls}</span><span>{r.latency_ms??"—"} ms · {r.images||0} {l("张","images")} · {r.seconds??0}s {r.input_tokens!=null && <> · {l("输入 / 输出","In / out")} {r.input_tokens} / {r.output_tokens??"—"} tokens</>}</span></div>)}</section>
      <section className="card"><h2>{l("费用记录 · 最近 200 条","Cost entries · latest 200")}</h2>
        {report.entries.map(e=><div className="ws-row" key={e.event_key}>
          <span>{e.provider?date(e.created):l("历史余额","Legacy")} · {e.project_id}</span>
          <span>{e.confirmed===null?(e.event_key.startsWith("review:")?l("待核对","Pending"):l("估算","Estimated")):l("已核对","Confirmed")} {money((e.confirmed??e.estimate)-e.refund,e.currency)}</span>
          <button className="btn small ghost" onClick={()=>settle(e)}>{l("核对金额","Reconcile")}</button></div>)}</section>
    </>}
  </main>;
}

type Overview = {ready:boolean;projects:number;assets:number;jobs:number;bytes:number;schema:string;free:number;total:number;mirror:boolean};

function SystemCenter({refresh}:{refresh:number}) {
  const {lang}=useI18n();
  const t=(zh:string,en:string)=>lang==="zh"?zh:en;
  const [info,setInfo]=useState<Overview>();
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    let timer:number;
    async function load(){
      try{
        const next=await request<Overview>("/workspace/maintenance/overview");
        if(active){setInfo(next);setError("");}
      }catch(e){if(active)setError((e as Error).message);}
      if(active)timer=window.setTimeout(load,15000);
    }
    void load();
    return ()=>{active=false;clearTimeout(timer);};
  },[refresh]);
  return <>
    <section className="card">
      <h2>{t("系统概览","System overview")}</h2>
      {error?<p role="alert">{error}</p>:!info?<p>{t("读取中…","Loading…")}</p>:<>
        {info.ready?<div className="system-stats">
          {[[t("项目","Projects"),info.projects],[t("去重素材","Unique assets"),info.assets],[t("渲染任务","Render jobs"),info.jobs],["SQLite · "+info.schema,(info.bytes/1048576).toFixed(2)+" MiB"]].map(([key,value])=>
            <div key={key}><small>{key}</small><strong>{value}</strong></div>)}
        </div>:<p role="status">{t("索引未就绪，请稍后刷新或检查数据库。","Index not ready. Refresh later or check the database.")}</p>}
        <div className="ws-row"><span>{t("磁盘剩余","Free disk")} · {(info.free/2**30).toFixed(2)} GiB</span>
          <meter aria-label={t("磁盘使用率","Disk usage")} max={info.total||1} value={info.total-info.free}/>
          <span>{info.mirror?t("镜像目录已配置","Mirror configured"):t("未配置镜像","No mirror configured")}</span>
        </div>
        {info.free<2**30&&<p role="alert">{t("剩余空间不足 1 GiB，请先清理磁盘。","Less than 1 GiB free. Free up disk space.")}</p>}
      </>}
    </section>
    <SystemDiagnostics/>
    <ProjectManager system refresh={refresh}/>
  </>;
}
