import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const functions = html.slice(html.indexOf('    function validTodoDate('), html.indexOf('    function todoRepeatOptions('));
const localDate = html.match(/    function localDateKey\(date\) \{[\s\S]*?\n    \}/)[0];
const context = vm.createContext({});
vm.runInContext(`${localDate}\n${functions}`, context);
const next = (item, after, inclusive = false) => context.nextTodoOccurrence(item, after, inclusive);
const period = overrides => ({ repeat: 'period', repeatStart: '2026-12-07', repeatEnd: '2026-12-31', repeatInterval: 3, repeatUnit: 'day', ...overrides });

test('custom day intervals stay anchored to start and include the end date', () => {
  const item = period({ repeatEnd: '2026-12-13' });
  assert.equal(next(item, '2026-12-07', true), '2026-12-07');
  assert.equal(next(item, '2026-12-07'), '2026-12-10');
  assert.equal(next(item, '2026-12-08', true), '2026-12-10');
  assert.equal(next(item, '2026-12-10'), '2026-12-13');
  assert.equal(next(item, '2026-12-13'), '');
  assert.equal(next(item, '2026-12-14', true), '');
  assert.equal(next(item, '2026-12-01'), '2026-12-07');
});

test('single-day periods allow exactly one occurrence', () => {
  const item = period({ repeatEnd: '2026-12-07' });
  assert.equal(next(item, '2026-12-07', true), '2026-12-07');
  assert.equal(next(item, '2026-12-07'), '');
});

test('weekly intervals cross year boundaries', () => {
  const item = period({ repeatInterval: 2, repeatUnit: 'week', repeatEnd: '2027-01-31' });
  assert.equal(next(item, '2026-12-21'), '2027-01-04');
});

test('monthly intervals use the original day after short months and leap days', () => {
  const item = period({ repeatStart: '2028-01-31', repeatEnd: '2028-05-31', repeatInterval: 1, repeatUnit: 'month' });
  assert.equal(next(item, '2028-01-31'), '2028-02-29');
  assert.equal(next(item, '2028-02-29'), '2028-03-31');
  assert.equal(next(item, '2028-03-31'), '2028-04-30');
  assert.equal(next(item, '2028-04-30'), '2028-05-31');
  assert.equal(next(item, '2028-05-31'), '');
  assert.equal(next({ ...item, repeatInterval: 2 }, '2028-01-31'), '2028-03-31');
});

test('invalid dates, reversed ranges and invalid frequencies never generate tasks', () => {
  for (const overrides of [
    { repeatStart: '' }, { repeatStart: '2026-02-30' }, { repeatEnd: '2026-12-01' },
    { repeatInterval: 0 }, { repeatInterval: -1 }, { repeatInterval: 1.5 },
    { repeatInterval: 1000 }, { repeatInterval: '2' }, { repeatUnit: 'year' },
  ]) assert.equal(next(period(overrides), '2026-12-07'), '');
});

test('existing daily, weekly and one-off rules retain their behavior', () => {
  assert.equal(next({ repeat: 'daily', due: '2026-12-07' }, '2026-12-07'), '2026-12-08');
  assert.equal(next({ repeat: 'weekly', due: '2026-12-07' }, '2026-12-07'), '2026-12-14');
  assert.equal(next({ repeat: 'once', due: '2026-12-07' }, '2026-12-07'), '');
});
