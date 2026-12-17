import { HistorySpace, WorkspaceMaintenance } from "./WorkspaceMaintenance";
import { useEffect, useState } from "react";
import { request } from "../api";
import { useI18n } from "../i18n";

type Item = {id:string; title:string; favorite:number; pinned:number; tags:string[]; revision:number; shot_count:number; updated_at:number; cover:string|null};
type Revision = {damaged?:boolean;id:string; note:string; created:number; revision:number};
type Backup = {automatic?:boolean;damaged?:boolean;id:string; created:number; count:number; bytes:number};
type List = {items:Item[];tags:string[];has_more:boolean};
type Bin = {id:string;title:string;deleted:number;purging?:boolean};
const date=(stamp:number)=>new Date(stamp*1000).toLocaleString();
const path="/workspace/projects";

export function ProjectManager({refresh,system=false}:{refresh:number;system?:boolean}){
  const {lang}=useI18n();
  const t=(cn:string,en:string)=>lang==="zh"?cn:en;
  const labels={all:t("全部项目","All"),favorites:t("收藏","Favorites"),recent:t("最近打开","Recent"),trash:t("回收站","Trash"),backup:t("备份恢复","Backups")};
  const [view,setView]=useState<keyof typeof labels>(system?"backup":"all");
  const [list,setList]=useState<List>({items:[],tags:[],has_more:false});
  const [bin,setBin]=useState<Bin[]>([]);
  const [backups,setBackups]=useState<{directory:string;items:Backup[]}>({directory:"",items:[]});
  const [q,setQ]=useState("");
  const [tag,setTag]=useState("");
  const [page,setPage]=useState(0);
  const [revision,setRevision]=useState(0);
  const [history,setHistory]=useState("");
  const [versions,setVersions]=useState<Revision[]>([]);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [loading,setLoading]=useState(true);
  useEffect(()=>{
    let active=true;
    const controller=new AbortController();
    const options={signal:controller.signal};
    setLoading(true);
    const timer=setTimeout(async()=>{
      try{
        const data=await (view==="trash"? request<Bin[]>("/workspace/trash",options):view==="backup"?request<typeof backups>("/workspace/backups",options):request<List>(path+"?"+new URLSearchParams({view,q,tag,offset:String(page*30)}),options));
        if(!active)return;
        if(Array.isArray(data))setBin(data);
        else if("directory" in data)setBackups(data);
        else {setList(data);if(page && !data.items.length)setPage(page-1);}
        if(history){
          const dates=await request<Revision[]>(path+"/"+history+"/versions",options);
          if(active)setVersions(dates);
        }
        if(active)setError("");
      }catch(e){if(active)setError((e as Error).message);}
      finally{if(active)setLoading(false);}
    },q?180:0);
    return ()=>{active=false;controller.abort();clearTimeout(timer);};
  },[view,q,tag,page,history,revision,refresh]);

  async function change(url:string,method="POST",body?:object){
    setBusy(true);setNotice("");setError("");
    try{
      const data=await request<{directory?:string}|undefined>(url,{method,body:body?JSON.stringify(body):undefined});
      if(method==="DELETE"&&!url.includes("/versions/"))setHistory("");
      if(method==="POST"&&url==="/workspace/backups")setNotice(t("完整备份已创建","Backup created"));
      if(data?.directory)setNotice(t("副本已恢复到 ","Copy restored to ")+data.directory);
      setRevision(r=>r+1);
    }catch(e){setError((e as Error).message);}
    finally{setBusy(false);}
  }
  const empty=<p className="muted">{t("暂无符合条件的记录","No matching records")}</p>;
  return <div className="pm">
    {!system&&<div className="ws-tabs">{(Object.keys(labels) as (keyof typeof labels)[]).map(v=><button key={v} className="btn small ghost" aria-pressed={view===v} onClick={()=>{setView(v);setPage(0);setTag("");setQ("");setHistory("");setNotice("");}}>{labels[v]}</button>)}</div>}
    {error&&<div role="alert">{error}</div>}
    {notice&&<p role="status">{notice}</p>}
    {busy&&<p role="status">{t("正在处理，请稍候…","Working…")}</p>}
    {view==="backup"?<><WorkspaceMaintenance refresh={refresh}/><section className="card">
      <h2>{t("本地工作区备份","Local workspace backup")}</h2>
      <p>{t("请先暂停编辑和生成。备份包含项目、媒体、历史、回收站、共享库与数据库，不含密钥配置。恢复会创建独立副本，不替换当前数据。","Pause edits and tasks first. Includes projects, media, history, trash, library and database. Excludes credentials. Restores to a new copy.")}</p>
      <p className="muted">{backups.directory}</p>
      <button disabled={busy} className="btn" onClick={()=>change("/workspace/backups")}>{t("创建完整备份","Create backup")}</button>
      {backups.items.map(b=>b.damaged?<p key={b.id}>{t("备份清单损坏","Damaged backup manifest")} · {b.id}</p>:<div key={b.id} className="ws-row"><span>{b.automatic?t("自动","Automatic"):t("手动","Manual")} · {date(b.created)} · {b.count} {t("个文件","files")} · {(b.bytes/1048576).toFixed(1)} MB</span>
        <button className="btn small ghost" disabled={busy} onClick={()=>change("/workspace/backups/"+b.id+"/restore")}>{t("校验并恢复副本","Verify and restore copy")}</button>
        <button className="btn small ghost" disabled={busy} onClick={()=>{
          if(window.confirm(t("仅限可信的异地备份。将校验内容并在新目录创建独立工作区，不覆盖当前数据。继续？","Only use a trusted migrated backup. Verify and restore to a new workspace?")))void change("/workspace/backups/"+b.id+"/restore?relocate=true");
        }}>{t("异地恢复","Restore migrated copy")}</button></div>)}
    </section></>:view==="trash"?<section className="card">
      <h2>{t("回收站 · 手动清理","Trash · manual cleanup")}</h2>
      {!loading&&!bin.length&&empty}
      {bin.map(p=><div className="ws-row" key={p.id}><span>{p.title} · {p.id} · {date(p.deleted)}</span>
        {!p.purging&&<button className="btn small ghost" disabled={busy} onClick={()=>change("/workspace/trash/"+p.id+"/restore")}>{t("恢复","Restore")}</button>}
        <button className="btn small danger" disabled={busy} onClick={()=>{
          if(window.prompt(t("永久删除项目及其媒体和历史，无法撤销。请输入项目 ID：","Permanently remove project, history and media. Enter ID: ")+p.id)===p.id)
            void change("/workspace/trash/"+p.id+"?confirm="+p.id,"DELETE");
        }}>{p.purging?t("\u91cd\u8bd5\u5220\u9664","Retry deletion"):t("永久删除","Delete forever")}</button></div>)}
    </section>:<>
      <div className="ws-tabs">
        <input type="search" value={q} maxLength={512} placeholder={t("搜索标题、脚本、分镜、提示词或标签","Search titles, scripts, shots, prompts or tags")} onChange={e=>{setQ(e.target.value);setPage(0);setHistory("");}}/>
        <select aria-label={t("项目标签","Tags")} value={tag} onChange={e=>{setTag(e.target.value);setPage(0);}}><option value="">{t("全部标签","All tags")}</option>{list.tags.map(x=><option key={x}>{x}</option>)}</select>
      </div>
      {!loading&&!list.items.length&&empty}
      {loading&&<small role="status">{t("正在加载项目…","Loading projects…")}</small>}
      {list.items.map(p=>{
        const url=path+"/"+p.id;
        const removeVersion=(v:Revision)=><button disabled={busy} className="btn small ghost" onClick={()=>{if(window.confirm(t("永久删除此历史版本？不会修改当前项目。","Permanently delete this version? Your current project will remain unchanged.")))void change(url+"/versions/"+v.id+"?confirm="+v.id,"DELETE");}}>{t("删除版本","Delete version")}</button>;
        const prefs=(data:object)=>change(url,"PATCH",data);
        return <article key={p.id} className="card">
          <div className="ws-row pm-heading">
            <a className="pm-preview" href={"#/p/"+p.id} aria-label={p.title}>{p.cover?<img loading="lazy" src={p.cover} alt=""/>:<span>{p.title.slice(0,1)}</span>}</a>
            <div><h2><a href={"#/p/"+p.id}>{p.title}</a></h2>
            <small>{date(p.updated_at)} · {p.shot_count} {t("个镜头","shots")} · v{p.revision}</small></div>
            <button className="btn small ghost" disabled={busy} aria-pressed={!!p.favorite} onClick={()=>prefs({favorite:!p.favorite})}>{p.favorite?"★ ":"☆ "}{labels.favorites}</button>
            <button className="btn small ghost" disabled={busy} aria-pressed={!!p.pinned} onClick={()=>prefs({pinned:!p.pinned})}>{p.pinned?t("取消置顶","Unpin"):t("置顶","Pin")}</button>
            <button className="btn small ghost" onClick={()=>{const value=window.prompt(t("用逗号分隔标签","Comma-separated tags"),p.tags.join(", "));if(value!==null)void prefs({tags:value.split(/[,，]/)});}}>{t("编辑标签","Edit tags")}</button>
            <button className="btn small ghost" onClick={()=>{setVersions([]);setHistory(history===p.id?"":p.id);}}>{t("历史版本","Versions")}</button>
            <button className="btn small ghost" disabled={busy} onClick={()=>{if(window.confirm(t("移入回收站？","Move to trash?")))void change("/projects/"+p.id,"DELETE");}}>{t("移入回收站","Move to trash")}</button>
          </div>
          <div className="ws-tabs">{p.tags.map(x=><button className="btn small ghost" key={x} onClick={()=>{setTag(x);setPage(0);}}>#{x}</button>)}</div>
          {history===p.id&&<section><button className="btn small" disabled={busy} onClick={()=>{const note=window.prompt(t("版本备注（可留空）","Version note (optional)"),"");if(note!==null)void change(url+"/versions?note="+encodeURIComponent(note));}}>{t("保存当前版本","Save version")}</button>
            <HistorySpace pid={p.id} key={revision}/>
            {versions.map(v=>v.damaged?<p key={v.id}>{t("版本文件损坏，无法恢复","Damaged version, restore unavailable")} · {date(v.created)} {removeVersion(v)}</p>:<div key={v.id} className="ws-row"><span>v{v.revision} · {date(v.created)} · {v.note}</span>
              <button className="btn small ghost" disabled={busy} onClick={()=>{if(window.confirm(t("将自动保存当前版本，再恢复所选内容。继续？","Save current version and restore this one?")))void change(url+"/versions/"+v.id+"/restore");}}>{t("恢复此版本","Restore version")}</button>{removeVersion(v)}</div>)}</section>}
        </article>;
      })}
      {(page>0||list.has_more)&&<div className="ws-tabs"><button className="btn small" aria-label={t("上一页","Previous page")} disabled={!page} onClick={()=>setPage(page-1)}>←</button>{page+1}<button className="btn small" aria-label={t("下一页","Next page")} disabled={!list.has_more} onClick={()=>setPage(page+1)}>→</button></div>}
    </>}
  </div>;
}
