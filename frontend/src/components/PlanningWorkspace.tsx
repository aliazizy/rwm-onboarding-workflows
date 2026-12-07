"use client";
import Link from 'next/link';
import {useProtected} from '@/context/AuthContext';
import {Topbar} from './Topbar';
import {Loading} from './State';
import {Icon} from './Icon';
import {planningLinks} from '@/lib/navigation';

export function PlanningWorkspace({section}: {section: typeof planningLinks[number]['href']}) {
  const {account,loading}=useProtected(true);
  const item=planningLinks.find(link=>link.href===section)!;
  if(loading)return <Loading/>;
  if(!account)return null;
  return <main className="shell"><Topbar/><div className="activitiesPage"><header><p className="eyebrow">YOUR PLANNING WORKSPACE</p><h1>{item.label}</h1><p>{item.description}</p></header>
    <section className="card planningEmpty"><Icon name={item.icon} width={36} height={36}/><h2>Planning tools are coming next</h2><p>This section is ready for future development. {item.label} records, calculations and editing are not available yet.</p><p>Your existing onboarding information remains in your client journey.</p><Link className="secondary" href="/workspace#cases">View client journeys</Link></section>
    <nav className="planningSections" aria-label="Planning sections">{planningLinks.map(link=><Link key={link.href} className="card" href={link.href} aria-current={section===link.href?'page':undefined}><Icon name={link.icon}/><strong>{link.label}</strong><span>{link.description}</span></Link>)}</nav>
  </div></main>;
}
