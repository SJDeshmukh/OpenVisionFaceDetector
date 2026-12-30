import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveLeaveTab } from './leaveTabs.js';

test('dashboard tracking link opens tracking for management', () => {
  assert.equal(resolveLeaveTab('tracking', false), 'tracking');
});

test('role defaults and personal tab restrictions are respected', () => {
  assert.equal(resolveLeaveTab(null, false), 'pending');
  assert.equal(resolveLeaveTab('history', true), 'history');
  assert.equal(resolveLeaveTab('tracking', true), 'new_request');
  assert.equal(resolveLeaveTab('invalid', false), 'pending');
});
