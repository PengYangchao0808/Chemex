import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

const plainTarget = { tagName: 'BODY', type: undefined };
const textarea = { tagName: 'TEXTAREA', type: undefined };
const textInput = { tagName: 'INPUT', type: 'text' };

test('A/E/R/D/N/S resolve to their actions on a non-input target', () => {
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget }).type, 'confirm');
  assert.equal(api.keymap.resolveKey({ key: 'e', target: plainTarget }).type, 'edit');
  assert.equal(api.keymap.resolveKey({ key: 'r', target: plainTarget }).type, 'reject');
  assert.equal(api.keymap.resolveKey({ key: 'd', target: plainTarget }).type, 'defer');
  assert.equal(api.keymap.resolveKey({ key: 'n', target: plainTarget }).type, 'next');
  assert.equal(api.keymap.resolveKey({ key: 's', target: plainTarget }).type, 'add');
});

test('shortcuts are ignored inside a text input or textarea, but Escape still closes', () => {
  assert.equal(api.keymap.resolveKey({ key: 'a', target: textarea }), null);
  assert.equal(api.keymap.resolveKey({ key: 'r', target: textInput }), null);
  assert.equal(api.keymap.resolveKey({ key: 'Escape', target: textarea }).type, 'escape');
  assert.equal(api.keymap.isTextInputTarget({ tagName: 'INPUT', type: 'checkbox' }), false);
});

test('? opens the shortcut sheet and J/K move the entry focus', () => {
  assert.equal(api.keymap.resolveKey({ key: '?', target: plainTarget }).type, 'help');
  assert.equal(api.keymap.resolveKey({ key: 'j', target: plainTarget }).type, 'next-entry');
  assert.equal(api.keymap.resolveKey({ key: 'ArrowUp', target: plainTarget }).type, 'prev-entry');
});

test('modified keys never trigger review actions', () => {
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget, ctrlKey: true }), null);
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget, metaKey: true }), null);
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget, altKey: true }), null);
});

test('the reject overlay accepts 1-9/0 as categories and swallows other letters', () => {
  assert.deepEqual(api.keymap.resolveKey({ key: '3', target: plainTarget, overlay: 'reject' }), { type: 'reject-category', index: 2 });
  assert.deepEqual(api.keymap.resolveKey({ key: '0', target: plainTarget, overlay: 'reject' }), { type: 'reject-category', index: 9 });
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget, overlay: 'reject' }), null);
  assert.equal(api.keymap.resolveKey({ key: 'Escape', target: plainTarget, overlay: 'help' }).type, 'escape');
  assert.equal(api.keymap.resolveKey({ key: 'a', target: plainTarget, overlay: 'help' }), null);
});

