import {post} from './api';
export interface Workflow {
  workflow_id:string;case_id:string;revision:number;state:string;activity_id:string|null;
  approval_expires_at:string;
  payload:{request:Record<string,unknown>;preparation?:{agenda:{availability:string}};
    draft?:{summary:string;notice:string;tasks:{title:string;source_quote:string}[]};
    confirmed_tasks?:{items:unknown[]}};
  events?:{action:string;actor_user_id:string;created_at:string}[];
}
export function workflowCommand(id:string,action:string,revision:number,key:string,data:unknown={},caseId?:string,signal?:AbortSignal){
 return post<Workflow>('/api/appointment-workflows/'+encodeURIComponent(id),
  {action,expected_revision:revision,event_key:key,data,case_id:caseId},{signal});
}
