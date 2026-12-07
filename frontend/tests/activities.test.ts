import test from 'node:test';
import assert from 'node:assert/strict';
import {activityActions, type Activity} from '../src/lib/activities.ts';
const base: Activity = {activity_id:'a',case_id:'c',kind:'Task',title:'Synthetic',recipient_user_id:'client',created_by:'adviser',due_date:'2026-10-23',starts_at:null,ends_at:null,status:'Open',display_status:'Open',revision:1,client_name:'Synthetic'};
test('task completion is assignee-only; cancellation belongs to creator; terminal tasks have no actions',()=>{
 assert.deepEqual(activityActions(base,'client'),['Complete']);
 assert.deepEqual(activityActions(base,'adviser'),['Cancel']);
 assert.deepEqual(activityActions(base,'outsider'),[]);
 assert.deepEqual(activityActions({...base,status:'Completed'},'client'),[]);
});
test('only invited user accepts a future appointment and past appointments have no actions',()=>{
 const now=new Date('2026-10-23T10:00Z');
 const appointment={...base,kind:'Appointment' as const,status:'Requested',starts_at:'2026-10-23T11:00Z',ends_at:'2026-10-23T12:00Z'};
 assert.deepEqual(activityActions(appointment,'client',now),['Accept','Decline','Propose time','Cancel']);
 assert.deepEqual(activityActions(appointment,'adviser',now),['Propose time','Cancel']);
 assert.deepEqual(activityActions(appointment,'outsider',now),[]);
 assert.deepEqual(activityActions(appointment,'client',new Date('2026-10-23T11:00Z')),[]);
 assert.deepEqual(activityActions({...appointment,status:'Confirmed'},'client',now),['Propose time','Cancel']);
});
test('notification mark-as-read is private to recipient and disappears once read',()=>{
 const note={...base,kind:'Notification' as const,status:'Unread'};
 assert.deepEqual(activityActions(note,'client'),['Read']);
 assert.deepEqual(activityActions(note,'adviser'),[]);
 assert.deepEqual(activityActions({...note,status:'Read'},'client'),[]);
});

test('counterproposer cannot accept their own offer; only assigned adviser completes ended sessions',()=>{
 const now=new Date('2026-10-23T10:00Z');
 const meeting={...base,kind:'Appointment' as const,status:'Requested',starts_at:'2026-10-24T11:00Z',ends_at:'2026-10-24T12:00Z',meeting_data:{response_user_id:'adviser'}};
 assert.deepEqual(activityActions(meeting,'client',now),['Propose time','Cancel']);
 assert.deepEqual(activityActions(meeting,'adviser',now),['Accept','Decline','Propose time','Cancel']);
 const ended={...meeting,status:'Confirmed',can_manage_session:true};
 assert.deepEqual(activityActions(ended,'adviser',new Date('2026-10-25T10:00Z')),['Complete']);
 assert.deepEqual(activityActions({...ended,can_manage_session:false},'client',new Date('2026-10-25T10:00Z')),[]);
});
