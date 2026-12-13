import React, { useEffect, useMemo, useState } from 'react';
import { Activity, CalendarDays, Check, Clock3, Download, FileText, Package, Printer, ShieldCheck, Users } from 'lucide-react';

const REPORTS = {
  appointments: { label: 'Appointments', roles: ['Receptionist', 'Clinician', 'Nurse / Assistant', 'Manager'], filters: ['clinician', 'status'] },
  patient_registrations: { label: 'Patient registrations', roles: ['Receptionist', 'Clinician', 'Nurse / Assistant', 'Manager'], filters: ['status'] },
  inventory_ledger: { label: 'Inventory ledger', roles: ['Inventory Officer', 'Manager'], filters: ['status'] },
  attendance: { label: 'Attendance', roles: ['HR Officer', 'Manager'], filters: ['department', 'status'] },
  leave: { label: 'Leave applications', roles: ['HR Officer', 'Manager'], filters: ['department', 'status'] },
  payroll: { label: 'Payroll', roles: ['Payroll Officer', 'Manager'], filters: ['status'] },
  audit: { label: 'Audit activity', roles: ['Auditor', 'Manager'], filters: ['status'] },
};
const localDay = (date) => `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
const initialStart = () => { const d = new Date(); d.setDate(d.getDate()-29); return localDay(d); };
const today = () => localDay(new Date());
const pretty = (value) => String(value ?? '—').replaceAll('_',' ');
const searchRows = (rows, query) => { const term=query.trim().toLowerCase(); return term ? rows.filter(row=>JSON.stringify(row).toLowerCase().includes(term)) : rows; };

export function RoleOverview({ data, setPage }) {
  const modules = data?.modules || {};
  const stats = [];
  if (modules.appointments) {
    const a = data.appointments || {};
    stats.push(['Today’s appointments', a.today ?? 0, <CalendarDays size={18}/>, 'violet']);
    stats.push(['Checked in', a.checked_in ?? 0, <Check size={18}/>, 'green']);
    stats.push(['Completed', a.completed ?? 0, <Activity size={18}/>, 'blue']);
    stats.push(['No shows', a.no_show ?? 0, <Clock3 size={18}/>, 'orange']);
  }
  if (modules.patient_registrations) stats.push(['New patient registrations', data.patient_registrations?.total ?? 0, <Users size={18}/>, 'blue']);
  if (modules.inventory) {
    const i = data.inventory || {};
    stats.push(['Low stock', i.low_stock ?? 0, <Package size={18}/>, 'orange']);
    stats.push(['Out of stock', i.out_of_stock ?? 0, <Package size={18}/>, 'violet']);
    stats.push(['Near expiry', i.near_expiry ?? 0, <Clock3 size={18}/>, 'orange']);
  }
  if (modules.workforce) {
    stats.push(['Attendance exceptions', data.workforce?.attendance_exceptions ?? 0, <Clock3 size={18}/>, 'orange']);
    stats.push(['Leave approvals pending', data.workforce?.pending_leave_approvals ?? 0, <Users size={18}/>, 'violet']);
  }
  if (modules.payroll) stats.push(['Payroll approvals pending', data.payroll?.pending_approval ?? 0, <FileText size={18}/>, 'blue']);
  if (modules.audit) stats.push(['Audit events', data.audit?.events ?? 0, <ShieldCheck size={18}/>, 'green']);
  return <>
    <div className="stats-grid reporting-stats">{stats.map(([title,value,icon,tone])=><div className="panel stat" key={title}><div className="stat-head"><span>{title}</span><div className={`stat-icon ${tone}`}>{icon}</div></div><div className="stat-value">{value}</div><div className="stat-foot">Updated from local records</div></div>)}</div>
    {modules.appointments && <div className="dashboard-grid reporting-grid"><div className="panel"><div className="panel-top"><div><h2>Appointment status</h2><p>Current date range · {data?.start_date} to {data?.end_date}</p></div><button className="text-action" onClick={()=>setPage('Appointments')}>Open schedule →</button></div><div className="report-status-list">{Object.entries(data?.appointments?.by_status || {}).map(([status,count])=><div key={status}><span>{pretty(status)}</span><b>{count}</b></div>)}</div></div><div className="panel"><div className="panel-top"><div><h2>Patient registrations</h2><p>Daily registration trend</p></div></div><div className="report-trend">{(data?.patient_registrations?.trend || []).slice(-8).map(row=><div key={row.date} title={`${row.date}: ${row.count}`}><i style={{height:`${Math.max(8,Math.min(100,row.count*18))}%`}}/><span>{row.date.slice(5)}</span></div>)}</div></div></div>}
    {(modules.inventory || modules.workforce || modules.payroll || modules.audit) && <div className="panel dashboard-section"><div className="panel-top"><div><h2>Operational overview</h2><p>Alerts and approvals available to your role</p></div><button className="text-action" onClick={()=>setPage('Reports')}>Open reports →</button></div><div className="report-status-list">{modules.inventory && Object.entries(data.inventory || {}).map(([k,v])=><div key={k}><span>{pretty(k)}</span><b>{v}</b></div>)}{modules.workforce && <><div><span>Active employees</span><b>{data.workforce?.active_employees ?? 0}</b></div><div><span>Pending leave approvals</span><b>{data.workforce?.pending_leave_approvals ?? 0}</b></div></>}{modules.payroll && Object.entries(data.payroll?.by_status || {}).map(([k,v])=><div key={k}><span>Payroll · {pretty(k)}</span><b>{v}</b></div>)}{modules.audit && <div><span>Audit events in range</span><b>{data.audit?.events ?? 0}</b></div>}</div></div>}
    <div className="report-date-note">Dashboard date range: {data?.start_date} to {data?.end_date}. Use Reports to change the period and export data.</div>
  </>;
}

export function ReportsPage({ api, download, user, setError }) {
  const roles = user?.roles || [];
  const options = useMemo(()=>Object.entries(REPORTS).filter(([,v])=>user?.is_admin || roles.some(role=>v.roles.includes(role))),[user]);
  const [report,setReport] = useState('');
  const [start,setStart] = useState(initialStart);
  const [end,setEnd] = useState(today);
  const [branch,setBranch] = useState('Carepoint Medical');
  const [clinician,setClinician] = useState('');
  const [department,setDepartment] = useState('');
  const [status,setStatus] = useState('');
  const [data,setData] = useState(null);
  const [search,setSearch] = useState('');
  const [busy,setBusy] = useState(false);
  useEffect(()=>{if(options.length && !options.some(([key])=>key===report))setReport(options[0][0]);},[options,report]);
  const meta = REPORTS[report];
  const query = () => {
    const params = new URLSearchParams({report,start_date:start,end_date:end,branch});
    if(clinician.trim())params.set('clinician',clinician.trim());
    if(department.trim())params.set('department',department.trim());
    if(status)params.set('status',status);
    return params.toString();
  };
  const run = async (event) => { event?.preventDefault(); setBusy(true); setError(''); try { setData(await api(`/reports/summary/?${query()}`)); } catch(e) { setData(null); setError(e.message); } finally { setBusy(false); } };
  useEffect(()=>{if(report)run();},[report]);
  const exportCsv = async () => {setBusy(true);try{await download(`/reports/export/?${query()}`)}catch(e){setError(e.message)}finally{setBusy(false)}};
  const printPdf = async () => {setBusy(true);try{await api(`/reports/print-log/?${query()}`,{method:'POST',body:'{}'});window.print()}catch(e){setError(e.message)}finally{setBusy(false)}};
  const selected = data?.selected_report;
  const visibleRows = searchRows(selected?.rows || [], search);
  const filters = meta?.filters || [];
  return <div className="reports-page">
    <form className="panel report-filters" onSubmit={run}>
      <div className="panel-top"><div><h2>Report filters</h2><p>Choose a date range and narrow the results.</p></div><span className="branch-note">Single branch configured</span></div>
      <div className="report-filter-grid">
        <label>Report<select value={report} onChange={e=>{setReport(e.target.value);setStatus('')}}>{options.map(([key,value])=><option key={key} value={key}>{value.label}</option>)}</select></label>
        <label>Start date<input type="date" value={start} max={end} onChange={e=>setStart(e.target.value)}/></label>
        <label>End date<input type="date" value={end} min={start} onChange={e=>setEnd(e.target.value)}/></label>
        <label>Branch<select value={branch} onChange={e=>setBranch(e.target.value)}><option>Carepoint Medical</option><option value="all">All branches</option></select></label>
        {filters.includes('clinician')&&<label>Clinician<input value={clinician} onChange={e=>setClinician(e.target.value)} placeholder="Any clinician"/></label>}
        {filters.includes('department')&&<label>Department<input value={department} onChange={e=>setDepartment(e.target.value)} placeholder="Any department"/></label>}
        {filters.includes('status')&&<label>Status<select value={status} onChange={e=>setStatus(e.target.value)}><option value="">All statuses</option>{statusChoices(report).map(s=><option key={s} value={s}>{pretty(s)}</option>)}</select></label>}
        <div className="report-filter-actions"><button className="btn btn-outline" type="submit" disabled={busy}>{busy?'Loading…':'Apply filters'}</button><button className="btn btn-primary" type="button" onClick={exportCsv} disabled={busy}><Download size={15}/> Export CSV</button><button className="btn btn-outline" type="button" onClick={printPdf} disabled={busy}><Printer size={15}/> Save as PDF</button></div>
      </div>
    </form>
    <div className="toolbar module-search"><div className="searchbox"><FileText size={17}/><input aria-label="Search report results" placeholder="Search report results..." value={search} onChange={e=>setSearch(e.target.value)}/></div></div>
    <div className="report-results-head"><div><h2>{meta?.label || 'Reports'}</h2><p>{start} to {end} · {branch==='all'?'All branches':'Carepoint Medical'}</p></div><div className="report-result-total"><b>{search ? visibleRows.length : (selected?.total ?? '—')}</b><span>matching rows</span></div></div>
    <div className="panel table-panel report-table"><div className="report-table-scroll">{visibleRows.length ? <table><thead><tr>{selected.columns.map(c=><th key={c}>{pretty(c).toUpperCase()}</th>)}</tr></thead><tbody>{visibleRows.map((row,i)=><tr key={i}>{row.map((v,j)=><td key={j}>{pretty(v)}</td>)}</tr>)}</tbody></table>:<div className="report-empty">{busy?'Loading report…':'No rows match these filters.'}</div>}</div></div>
    <div className="report-disclaimer"><ShieldCheck size={14}/> Exports are permission checked and logged. PDF uses your browser’s print dialog.</div>
  </div>;
}

function statusChoices(report) {
  return ({appointments:['booked','confirmed','checked_in','in_progress','completed','cancelled','no_show'],patient_registrations:['active','archived'],inventory_ledger:['opening','receipt','issue','adjustment','transfer_out','transfer_in'],attendance:['present','absent','late','leave','holiday'],leave:['pending','approved','rejected','cancelled'],payroll:['review','locked','paid'],audit:[]})[report] || [];
}
