/** Shared route labels for the sidebar, mobile drawer and relationship views. */
export const relationshipLinks = [
  {label: 'Appointments', href: '/appointments', icon: 'calendar', kind: 'Appointment'},
  {label: 'Messages', href: '/messages', icon: 'message', kind: 'Notification'},
  {label: 'Tasks', href: '/tasks', icon: 'check', kind: 'Task'},
] as const;
export const planningLinks = [
  {label: 'Goals & Planning', href: '/goals', icon: 'target', description: 'Set and track personal financial goals, priorities and planning scenarios.'},
  {label: 'Cash Flow', href: '/cash-flow', icon: 'chart', description: 'Understand income, expenditure and the money available for your plans.'},
  {label: 'Liabilities', href: '/liabilities', icon: 'file', description: 'Review borrowing, repayments and outstanding financial commitments.'},
  {label: 'Insurance', href: '/insurance', icon: 'shield', description: 'Review protection needs, policies and future coverage requirements.'},
  {label: 'Retirement', href: '/retirement', icon: 'leaf', description: 'Explore retirement goals, pensions and future income requirements.'},
] as const;
export function activityHref(kind: string, id: string) {
  const route = relationshipLinks.find(link => link.kind === kind)?.href || '/activities';
  const encoded = encodeURIComponent(id);
  return `${route}?activity=${encoded}#${encoded}`;
}
