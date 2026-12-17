import { useEffect, useState } from "react";
import { request } from "../api";
import { useI18n } from "../i18n";

type Policy = {running:boolean;checked:number;due:number;enabled:boolean; hours:number; keep:number; last:number; error:string; retry:number};
type Health = {archives:{created:number;size:number}[]; schema:string; sqlite:string; reusable:number; tables:Record<string,number>; consistent:boolean; project_index:number; project_search:number; database:number; free:number; pending:number};
const size=(bytes:number)=> bytes>=1073741824 ? (bytes/1073741824).toFixed(1)+" GiB" :
  bytes>=1048576 ? (bytes/1048576).toFixed(1)+" MiB" : Math.ceil(bytes/1024)+" KiB";
const when=(s:number)=>new Date(s*1000).toLocaleString();

export function WorkspaceMaintenance({refresh}:{refresh:number}){
  const {lang}=useI18n();
  const t=(cn:string,en:string)=>lang==="zh"?cn:en;
  const [policy,setPolicy]=useState<Policy>();
  const [report,setReport]=useState<Health>();
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    request<Policy>("/workspace/schedule").then(p=>{if(active)setPolicy(p);})
      .catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[refresh]);
  useEffect(()=>{
    let active=true;
    const timer=window.setInterval(()=>{
      if(document.hidden||busy)return;
      request<Policy>("/workspace/schedule").then(next=>{
        if(active)setPolicy(prev=>prev?{...next,enabled:prev.enabled,hours:prev.hours,keep:prev.keep}:next);
      }).catch(e=>{if(active)setError(e.message);});
    },30000);
    return ()=>{active=false;window.clearInterval(timer);};
  },[busy]);
  const [progress,setProgress]=useState<{phase:string;done:number;total:number}|null>(null);
  useEffect(()=>{
    if(!busy)return;
    let active=true;
    const id=window.setInterval(()=>request<typeof progress>("/workspace/maintenance/progress")
      .then(p=>{if(active)setProgress(p);}).catch(()=>{}),750);
    return ()=>{active=false;window.clearInterval(id);setProgress(null);};
  },[busy]);
  async function run(action:"save"|"inspect"|"repair"|"archive"|"compact"){
    if(action==="compact"&&!window.confirm(t("暂停编辑后归档并压缩数据库？期间写入可能等待。","Pause editing, archive and compact? Writes may wait.")))return;
    if(action==="repair"&&!window.confirm(t("暂停编辑后重建项目索引？项目文件会保留。","Pause edits and rebuild the project index? Project files will be preserved.")))return;
    setBusy(true);setError("");setMessage("");
    try{
      if(action==="compact"||action==="archive"){
        const data=await request<{archive:string;before:number;after:number}>("/workspace/maintenance/archive?compact="+(action==="compact"),{method:"POST"});
        setReport(undefined);
        setMessage(t("数据库已归档（不含媒体）","Database archived without media")+" · "+data.archive+" · "+size(data.before)+" → "+size(data.after));
      }else if(action==="save"&&policy){
        const {enabled,hours,keep}=policy;
        setPolicy(await request<Policy>("/workspace/schedule",{method:"PUT",body:JSON.stringify({enabled,hours,keep})}));
        setMessage(t("备份计划已保存","Schedule saved"));
      }else{
        setReport(undefined);
        setReport(await request<Health>("/workspace/maintenance?rebuild="+(action==="repair"),{method:"POST"}));
        if(action==="repair")setMessage(t("索引已重建并优化","Index rebuilt and optimized"));
      }
    }catch(e){setError((e as Error).message);}
    finally{setBusy(false);}
  }
  return <div className="pm-tools">
    <form className="card" onSubmit={e=>{e.preventDefault();void run("save");}}>
      <h2>{t("自动备份","Automatic backups")}</h2>
      {policy&&<>
        <label><input type="checkbox" checked={policy.enabled} onChange={e=>setPolicy({...policy,enabled:e.target.checked})}/>{t("启用定时备份","Enable scheduled backups")}</label>
        <div className="pm-interval">
          <label>{t("间隔（小时）","Interval (hours)")}<input required type="number" min={1} max={720} value={policy.hours||""} onChange={e=>setPolicy({...policy,hours:Number(e.target.value)})}/></label>
          <label>{t("保留份数","Copies to keep")}<input required type="number" min={1} max={30} value={policy.keep||""} onChange={e=>setPolicy({...policy,keep:Number(e.target.value)})}/></label>
        </div>
        <small>{t("服务运行期间每分钟检查一次。首次启用后将在下一次检查时备份。成功后仅清理超出份数的自动副本。","Checked every minute while running. The first backup runs at the next check. Only excess automatic copies expire after a successful backup.")}</small>
        {policy.enabled&&<div>
          <strong role={policy.running?"status":"alert"}>{policy.running?t("调度器运行中","Scheduler running"):t("调度器未运行","Scheduler stopped")}</strong>
          {policy.checked>0&&<p>{t("上次检查","Last check")} · {when(policy.checked)}</p>}
          <p>{t("下次备份","Next backup")} · {policy.due>Date.now()/1000?when(policy.due):t("下次检查时执行","At next check")}</p>
        </div>}
        {policy.last>0&&<p>{t("上次成功","Last success")} · {when(policy.last)}</p>}
        {policy.error&&<p role="alert">{policy.error} · {t("重试检查","Retry check")} {when(policy.retry)}</p>}
        <button className="btn small" disabled={busy}>{t("保存计划","Save schedule")}</button>
      </>}
    </form>
    <section className="card">
      <h2>{t("数据库维护","Database maintenance")}</h2>
      <small>{t("检查 SQLite 完整性、外键和搜索索引。重建期间请暂停编辑。","Check SQLite integrity, foreign keys and the search index. Pause edits during rebuild.")}</small>
      <div className="ws-tabs">
        <button className="btn small" disabled={busy} onClick={()=>run("inspect")}>{t("健康检查","Check health")}</button>
        <button className="btn small ghost" disabled={busy} onClick={()=>run("repair")}>{t("重建并优化索引","Rebuild and optimize")}</button>
      </div>
      <div className="ws-tabs">
        <button className="btn small ghost" disabled={busy} onClick={()=>run("archive")}>{t("归档数据库","Archive database")}</button>
        <button className="btn small ghost" disabled={busy} onClick={()=>run("compact")}>{t("归档并压缩","Archive and compact")}</button>
      </div>
      {progress&&<label>{progress.phase==="compact"?t("压缩期间请暂停写入","Compacting. Pause writes."):progress.phase==="archive"?t("正在归档","Archiving"):progress.phase==="scan"?t("扫描目录","Scanning"):t("写入索引","Indexing")} {progress.done}/{progress.total}
        <progress value={progress.done} max={progress.total||1}/></label>}
      {report&&<>
        <p>SQLite {report.sqlite} · {t("结构版本","Schema")} {report.schema} · {t("可复用空间","Reusable space")} {size(report.reusable)}</p>
        {report.archives.length>0&&<details><summary>{t("最近数据库归档大小","Recent database archive sizes")}</summary>
          <dl>{report.archives.map((entry,i)=><div key={i}><dt>{when(entry.created)}</dt><dd>{size(entry.size)}</dd></div>)}</dl>
        </details>}
        <details><summary>{t("数据表记录数","Table counts")}</summary>
          <dl>{Object.entries(report.tables).map(([name,count])=><div key={name}><dt>{name}</dt><dd>{count}</dd></div>)}</dl>
        </details>
        <a download="sqlite-health.json" href={"data:application/json;charset=utf-8,"+encodeURIComponent(JSON.stringify(report,null,2))}>{t("下载数据库报告","Download database report")}</a>
        <strong role="status">{report.consistent?t("完整性与索引检查通过","Integrity and index checks passed"):t("索引异常，请重建","Index mismatch, rebuild required")}</strong>
        <dl>{[[t("项目 / 搜索记录","Projects / searchable"),report.project_index+" / "+report.project_search],
          [t("待核对请求","Pending requests"),report.pending],[t("数据库主文件","Database file"),size(report.database)],[t("磁盘可用","Free space"),size(report.free)]].map(([key,val])=><div key={key}><dt>{key}</dt><dd>{val}</dd></div>)}</dl>
      </>}
    </section>
    {error&&<p role="alert">{error}</p>}
    {(busy||message)&&<p role="status">{busy?t("处理中…","Working…"):message}</p>}
  </div>;
}

export function HistorySpace({pid}:{pid:string}){
  const {lang}=useI18n();
  const t=(cn:string,en:string)=>lang==="zh"?cn:en;
  const [info,setInfo]=useState<{bytes:number;unused:number}>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function scan(clean=false){
    if(clean&&!window.confirm(t("只清理已无历史版本引用的副本？","Remove copies no longer referenced by any version?")))return;
    setBusy(true);setError("");
    try{
      const r=await request<{bytes:number;unused:number;removed:number}>("/workspace/projects/"+pid+"/history-space"+(clean?"?confirm="+pid:""),{method:"POST"});
      setInfo({bytes:r.bytes-r.removed,unused:r.unused-r.removed});
    }catch(e){setError((e as Error).message);}
    finally{setBusy(false);}
  }
  return <div className="ws-row">
    <button disabled={busy} className="btn small ghost" onClick={()=>scan()}>{t("分析历史空间","Analyze storage")}</button>
    {info&&<span>{t("历史占用","History")} {size(info.bytes)} · {t("可清理","Unused")} {size(info.unused)}</span>}
    {!!info?.unused&&<button disabled={busy} className="btn small ghost" onClick={()=>scan(true)}>{t("清理无引用副本","Clean unused copies")}</button>}
    {error&&<span role="alert">{error}</span>}
  </div>;
}
