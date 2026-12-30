const PERSONAL_TABS = ['new_request', 'history'];
const MANAGEMENT_TABS = ['pending', 'tracking', 'parents', 'history', 'workflow'];

export function resolveLeaveTab(requestedTab, isRegularUser) {
  const allowed = isRegularUser ? PERSONAL_TABS : MANAGEMENT_TABS;
  return allowed.includes(requestedTab) ? requestedTab : (isRegularUser ? 'new_request' : 'pending');
}
