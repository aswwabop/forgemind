import json
import shutil
import subprocess
import unittest

from forgemind._console import ASSETS


# Fetch deliberately ignores aborts: generation checks must also protect promises
# whose headers or bodies have already resolved. Every response is released by a test.
HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {source, scenario, outcome, stage, action, queryKind, phase, invalidField} =
  JSON.parse(fs.readFileSync(0, 'utf8'));

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.childNodes = [];
    this.text = '';
    this.className = '';
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.listeners = new Map();
    this.attributes = {};
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  set textContent(value) {
    this.replaceChildren();
    this.text = String(value);
  }
  get textContent() {
    return this.text + this.childNodes.map(node => node.textContent).join('');
  }
  set innerHTML(value) { throw new Error('Operator data must use textContent'); }
  append(...nodes) { this.childNodes.push(...nodes); }
  replaceChildren(...nodes) { this.text = ''; this.childNodes = [...nodes]; }
  addEventListener(type, listener) {
    const listeners = this.listeners.get(type) || [];
    listeners.push(listener);
    this.listeners.set(type, listeners);
  }
  querySelector(selector) {
    assert.equal(selector, 'table:last-of-type tbody');
    const descendants = node => node.childNodes.flatMap(child => [child, ...descendants(child)]);
    const tables = descendants(this).filter(node => node.tagName === 'table');
    return tables.at(-1)?.childNodes.find(node => node.tagName === 'tbody') || null;
  }
}

const nodes = Object.fromEntries([
  'lookup', 'kind', 'key', 'token', 'credential', 'result', 'message',
  'updated', 'clear', 'refresh', 'load-more', 'agents-btn', 'agents-result'
].map(id => [id, new Element(id)]));
nodes.kind.value = 'task';
for (const id of ['clear', 'refresh', 'load-more']) nodes[id].hidden = true;
const document = {
  querySelector(selector) {
    assert.ok(selector.startsWith('#'));
    assert.ok(nodes[selector.slice(1)], 'Unknown DOM selector ' + selector);
    return nodes[selector.slice(1)];
  },
  createElement(tag) { return new Element(tag); },
  createElementNS(namespace, tag) {
    assert.equal(namespace, 'http://www.w3.org/2000/svg');
    return new Element(tag);
  }
};

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  let settled = false;
  return {
    promise,
    resolve(value) { assert.ok(!settled); settled = true; resolve(value); },
    reject(error) { assert.ok(!settled); settled = true; reject(error); }
  };
}
const requests = [];
function fetch(url, options) {
  assert.ok(options.signal instanceof AbortSignal, 'Fetch must receive an AbortSignal');
  assert.equal(options.signal.aborted, false, 'New fetches must have a live signal');
  assert.equal(options.cache, 'no-store');
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.headers.Accept, 'application/json');
  const request = {url, options: {...options, headers: {...options.headers}},
                   signal: options.signal, abortEvents: 0, pending: deferred(), jsonCalls: 0};
  options.signal.addEventListener('abort', () => { request.abortEvents++; });
  requests.push(request);
  return request.pending.promise;
}
function headers(request, status = 200) {
  assert.equal(request.body, undefined);
  request.body = deferred();
  request.pending.resolve({
    ok: status >= 200 && status < 300, status,
    json() { request.jsonCalls++; return request.body.promise; }
  });
}
function reply(request, data, status = 200) {
  headers(request, status);
  request.body.resolve(data);
}
function settleOld(request, data) {
  if (outcome === 'success') {
    if (stage === 'body') request.body.resolve(data);
    else reply(request, data);
  } else if (outcome === 'unauthorized') {
    assert.equal(stage, 'fetch');
    reply(request, {}, 401);
  } else {
    const error = new Error('Old request failed');
    if (outcome === 'abort') error.name = 'AbortError';
    (stage === 'body' ? request.body : request.pending).reject(error);
  }
}
const errors = [];
function fire(id, type = 'click') {
  let prevented = false;
  for (const listener of nodes[id].listeners.get(type) || []) {
    const value = listener({preventDefault() { prevented = true; }});
    if (value && typeof value.then === 'function') value.catch(error => errors.push(error));
  }
  if (type === 'submit') assert.ok(prevented);
}
async function flush() {
  // Drain the finite fetch -> json -> get -> readEvents -> listener chain.
  for (let i = 0; i < 16; i++) await Promise.resolve();
  assert.deepEqual(errors, []);
}
function submit(kind, id, token = 'token-A') {
  nodes.kind.value = kind;
  nodes.key.value = id;
  nodes.token.value = token;
  fire('lookup', 'submit');
  return requests.at(-1);
}
function tree(node) {
  return {tag: node.tagName, text: node.text, className: node.className,
          hidden: node.hidden, disabled: node.disabled, value: node.value,
          children: node.childNodes.map(tree)};
}
function snapshot() {
  return JSON.stringify(Object.fromEntries(Object.entries(nodes).map(([id, node]) => [id, tree(node)])));
}
function task(id, version = 1) {
  return {id, version, status: 'completed', expert_id: 'expert', attempts: 1,
          revisions: 0, input_tokens: 1, output_tokens: 2, deadline_at: null, retry_at: null};
}
function page(ids, cursor, version = 1) {
  return {events: ids.map(id => ({id, type: 'task.completed', created_at: 'now', reason_code: null})),
          next_cursor: cursor, task_version: version};
}
function graph(id) {
  return {graph_id: id, nodes: [{name: '<b>node</b>', parents: ['<parent>'], task: task('graph-task')}]};
}
function diamondGraph(id) {
  const node = (name, parents, status) => ({
    name, parents, task: {...task('task-' + name), status}
  });
  return {graph_id: id, nodes: [
    node('a', [], 'completed'), node('b', ['a'], 'running'),
    node('c', ['a'], 'failed'), node('d', ['b', 'c'], 'created'),
    node('e', ['f'], 'cancelled'), node('f', ['e'], 'created'),
    node('g', ['a', 'd'], 'created'), node('h', ['e'], 'created')
  ]};
}
function expectTask(request, id, token = 'token-A') {
  assert.equal(request.url, '/v1/tasks/' + encodeURIComponent(id));
  assert.equal(request.options.headers.Authorization, 'Bearer ' + token);
}
function expectGraph(request, id, token = 'token-A') {
  const url = new URL(request.url, 'http://console.invalid');
  assert.equal(url.pathname, '/v1/graph');
  assert.equal(url.searchParams.get('graph_id'), id);
  assert.equal(request.options.headers.Authorization, 'Bearer ' + token);
}
function expectEvents(request, id, cursor = null, token = 'token-A') {
  const url = new URL(request.url, 'http://console.invalid');
  assert.equal(url.pathname, '/v1/tasks/' + encodeURIComponent(id) + '/events');
  assert.equal(url.searchParams.get('limit'), '50');
  assert.equal(url.searchParams.get('cursor'), cursor);
  assert.equal(request.options.headers.Authorization, 'Bearer ' + token);
}
function eventIds() {
  return nodes.result.querySelector('table:last-of-type tbody').childNodes.map(row => row.childNodes[0].textContent);
}
async function initialTask(id = 'A /?中文', cursor = 'old /?&=中文') {
  const first = submit('task', id);
  expectTask(first, id);
  reply(first, task(id));
  await flush();
  const events = requests.at(-1);
  expectEvents(events, id);
  reply(events, page(['initial'], cursor));
  await flush();
  assert.equal(nodes.message.textContent, 'Snapshot loaded.');
  return id;
}
function assertLocked() {
  assert.equal(nodes.result.childNodes.length, 0);
  assert.equal(nodes.message.textContent, 'Locked. The token was cleared from this tab.');
  assert.equal(nodes.updated.textContent, '');
  assert.equal(nodes.token.value, '');
  assert.equal(nodes.credential.hidden, false);
  for (const id of ['clear', 'refresh', 'load-more']) assert.equal(nodes[id].hidden, true);
  assert.equal(nodes['load-more'].disabled, false);
}

vm.runInNewContext(source, {document, fetch, URLSearchParams, AbortController, Error});

const scenarios = {
  async interrupted_lookup() {
    const id = 'old /?&=中文';
    const first = submit(queryKind, id);
    if (queryKind === 'graph') expectGraph(first, id);
    else expectTask(first, id);
    let old = first;
    if (phase === 'events') {
      assert.equal(queryKind, 'task');
      reply(first, task(id)); await flush();
      old = requests.at(-1);
      expectEvents(old, id);
    }
    if (stage === 'body') {
      headers(old); await flush();
      assert.equal(old.jsonCalls, 1);
    }
    const oldRequests = [...requests];
    let fresh, freshKind, freshId, freshToken;
    if (action === 'lock' || action === 'new_token') {
      fire('clear'); assertLocked();
    }
    if (action === 'refresh') {
      nodes.kind.value = 'graph'; nodes.key.value = 'unsubmitted'; nodes.token.value = 'unsubmitted';
      fire('refresh');
      fresh = requests.at(-1); freshKind = queryKind; freshId = id; freshToken = 'token-A';
    } else if (action === 'submit' || action === 'new_token') {
      freshKind = 'task'; freshId = 'new /?&=中文'; freshToken = 'token-B';
      fresh = submit(freshKind, freshId, freshToken);
    }
    for (const request of oldRequests) {
      assert.equal(request.signal.aborted, true);
      assert.equal(request.abortEvents, 1, 'Invalidation must dispatch abort to every old fetch');
      assert.equal(request.options.headers.Authorization, 'Bearer token-A');
    }
    if (fresh) {
      assert.notEqual(fresh.signal, old.signal);
      assert.equal(fresh.signal.aborted, false);
      if (freshKind === 'graph') {
        expectGraph(fresh, freshId, freshToken);
        reply(fresh, graph(freshId)); await flush();
        assert.equal(nodes.message.textContent, 'Loaded 1 nodes.');
      } else {
        expectTask(fresh, freshId, freshToken);
        reply(fresh, task(freshId, 2)); await flush();
        const events = requests.at(-1);
        expectEvents(events, freshId, null, freshToken);
        reply(events, page(['fresh-event'], 'fresh-cursor', 2)); await flush();
        assert.equal(nodes.message.textContent, 'Snapshot loaded.');
        assert.deepEqual(eventIds(), ['fresh-event']);
      }
    }
    const before = snapshot();
    const count = requests.length;
    settleOld(old, phase === 'events' ? page(['old-event'], 'old-cursor') :
      queryKind === 'graph' ? graph(id) : task(id));
    await flush();
    assert.equal(snapshot(), before, 'Stale success, error, or undefined must not change any UI');
    assert.equal(requests.length, count, 'Stale task lookups must not start events');
    assert.equal(old.jsonCalls, stage === 'body' ? 1 : 0, 'Stale headers must skip body decoding');
    for (const request of oldRequests) {
      assert.equal(request.options.headers.Authorization, 'Bearer token-A', 'Old fetch retains its token');
    }
    if (action === 'lock') {
      assertLocked(); fire('refresh'); await flush();
      assert.equal(requests.length, count);
      assert.equal(snapshot(), before);
    }
  },
  async invalid_lookup() {
    const initial = snapshot();
    fire('refresh'); await flush();
    assert.equal(requests.length, 0, 'Refresh without a committed query must be inert');
    assert.equal(snapshot(), initial);
    const id = 'committed';
    let pending;
    if (phase === 'more') {
      await initialTask(id, 'committed-cursor');
      fire('load-more'); pending = requests.at(-1);
    } else {
      pending = submit('task', id);
      if (phase === 'events') {
        reply(pending, task(id)); await flush(); pending = requests.at(-1);
      }
    }
    nodes.kind.value = invalidField === 'kind' ? '' : 'graph';
    nodes.key.value = invalidField === 'id' ? '' : 'uncommitted';
    nodes.token.value = invalidField === 'token' ? '' : 'uncommitted-token';
    const before = snapshot();
    const count = requests.length;
    // Dispatch directly to exercise defensive validation, independently of HTML required.
    fire('lookup', 'submit'); await flush();
    assert.equal(requests.length, count);
    assert.equal(pending.signal.aborted, false, 'Invalid submit must preserve active work');
    assert.equal(pending.abortEvents, 0);
    assert.equal(snapshot(), before, 'Invalid submit must preserve all rendered and loading state');
    if (phase === 'snapshot') {
      reply(pending, task(id)); await flush(); pending = requests.at(-1);
      expectEvents(pending, id);
    }
    if (phase === 'more') {
      fire('load-more'); assert.equal(requests.length, count);
    }
    reply(pending, page(['committed-event'], 'next-cursor')); await flush();
    assert.equal(nodes['load-more'].disabled, false);
    assert.deepEqual(eventIds(), phase === 'more' ? ['initial', 'committed-event'] : ['committed-event']);
    fire('refresh');
    const fresh = requests.at(-1);
    expectTask(fresh, id, 'token-A');
    assert.equal(pending.signal.aborted, true);
    reply(fresh, task(id, 2)); await flush();
    expectEvents(requests.at(-1), id, null, 'token-A');
    reply(requests.at(-1), page(['refreshed'], null, 2)); await flush();
    assert.deepEqual(eventIds(), ['refreshed']);
  },
  async more_retry() {
    const id = await initialTask('retry', 'first-cursor');
    const rendered = tree(nodes.result);
    const version = nodes.updated.textContent;
    const count = requests.length;
    for (let i = 0; i < 5; i++) fire('load-more');
    assert.equal(requests.length, count + 1);
    const failed = requests.at(-1);
    expectEvents(failed, id, 'first-cursor');
    if (stage === 'body') { headers(failed); await flush(); }
    (stage === 'body' ? failed.body : failed.pending).reject(new Error('Events connection lost'));
    await flush();
    assert.equal(nodes.message.textContent, 'Events connection lost');
    assert.deepEqual(tree(nodes.result), rendered);
    assert.equal(nodes.updated.textContent, version);
    assert.equal(nodes['load-more'].disabled, false);
    assert.equal(nodes['load-more'].hidden, false);
    for (let i = 0; i < 5; i++) fire('load-more');
    assert.equal(requests.length, count + 2);
    const retry = requests.at(-1);
    expectEvents(retry, id, 'first-cursor');
    assert.equal(retry.signal, failed.signal, 'Retry belongs to the same generation');
    assert.equal(retry.signal.aborted, false);
    reply(retry, page(['second-page'], 'second-cursor', 2)); await flush();
    assert.deepEqual(eventIds(), ['initial', 'second-page']);
    assert.equal(nodes.message.textContent, 'Snapshot loaded.', 'Successful retry must clear the old error');
    for (let i = 0; i < 5; i++) fire('load-more');
    assert.equal(requests.length, count + 3);
    expectEvents(requests.at(-1), id, 'second-cursor');
    reply(requests.at(-1), page(['third-page'], null, 3)); await flush();
    assert.deepEqual(eventIds(), ['initial', 'second-page', 'third-page']);
    assert.equal(nodes['load-more'].hidden, true);
    assert.equal(nodes['load-more'].disabled, false);
  },
  async current_errors() {
    let pending;
    let rendered;
    if (phase === 'more') {
      await initialTask('current', 'current-cursor');
      fire('load-more'); pending = requests.at(-1);
    } else {
      pending = submit(queryKind, 'current');
      if (phase === 'events') {
        reply(pending, task('current')); await flush(); pending = requests.at(-1);
      }
    }
    if (phase === 'events' || phase === 'more') {
      rendered = tree(nodes.result);
    }
    if (outcome === 'unauthorized') reply(pending, {}, 401);
    else if (stage === 'body') {
      headers(pending); await flush(); pending.body.reject(new Error('Current body failed'));
    } else pending.pending.reject(new Error('Current connection failed'));
    await flush();
    assert.equal(nodes.message.textContent, outcome === 'unauthorized' ? 'Operator token rejected.' :
      stage === 'body' ? 'Current body failed' : 'Current connection failed');
    if (phase === 'events' || phase === 'more') {
      assert.deepEqual(tree(nodes.result), rendered, 'Events failure must retain the rendered task');
      assert.ok(nodes.result.textContent.includes('current'));
      assert.ok(!nodes.result.textContent.includes('No snapshot is available.'));
    } else assert.equal(nodes.result.textContent, 'No snapshot is available.');
    assert.equal(pending.signal.aborted, false);
    assert.equal(pending.jsonCalls, outcome === 'unauthorized' || stage !== 'body' ? 0 : 1);
    if (phase === 'more') {
      assert.equal(nodes['load-more'].disabled, false);
      assert.equal(nodes['load-more'].hidden, false);
    }
  },
  async reordered_tasks() {
    const a = submit('task', 'A /?中文');
    if (stage === 'body') { headers(a); await flush(); assert.equal(a.jsonCalls, 1); }
    const b = submit('task', 'B /?中文', 'token-B');
    assert.equal(a.options.signal.aborted, true);
    assert.equal(b.options.signal.aborted, false);
    expectTask(b, 'B /?中文', 'token-B');
    reply(b, task('B /?中文', 2));
    await flush();
    assert.equal(requests.length, 3);
    expectEvents(requests[2], 'B /?中文', null, 'token-B');
    reply(requests[2], page(['B-event'], 'B-cursor', 2));
    await flush();
    const before = snapshot();
    if (stage === 'body') a.body.resolve(task('A /?中文'));
    else reply(a, task('A /?中文'));
    await flush();
    assert.equal(snapshot(), before);
    assert.equal(nodes.message.textContent, 'Snapshot loaded.');
    assert.ok(nodes.result.textContent.includes('B /?中文'));
    assert.ok(!nodes.result.textContent.includes('A /?中文'));
    assert.deepEqual(eventIds(), ['B-event']);
    assert.equal(requests.length, 3, 'A must not start events using the mutable B identity');
  },
  async stale_events() {
    const a = submit('task', 'A');
    reply(a, task('A')); await flush();
    const eventsA = requests.at(-1);
    expectEvents(eventsA, 'A');
    headers(eventsA); await flush();
    assert.equal(eventsA.jsonCalls, 1);
    const b = submit('task', 'B', 'token-B');
    assert.equal(eventsA.options.signal.aborted, true);
    reply(b, task('B', 2)); await flush();
    reply(requests.at(-1), page(['B-event'], 'B-cursor', 2)); await flush();
    const before = snapshot();
    if (outcome === 'failure') eventsA.body.reject(new Error('stale events failure'));
    else eventsA.body.resolve(page(['A-event'], 'A-cursor'));
    await flush();
    assert.equal(snapshot(), before);
    fire('load-more');
    expectEvents(requests.at(-1), 'B', 'B-cursor', 'token-B');
    reply(requests.at(-1), page([], null, 2)); await flush();
  },
  async graph_lock() {
    const request = submit('graph', 'G /?&=中文');
    const url = new URL(request.url, 'http://console.invalid');
    assert.equal(url.searchParams.get('graph_id'), 'G /?&=中文');
    if (stage === 'body') { headers(request); await flush(); }
    fire('clear');
    assert.equal(request.options.signal.aborted, true);
    assertLocked();
    const before = snapshot();
    if (outcome === 'failure') {
      (stage === 'body' ? request.body : request.pending).reject(new Error('stale graph failure'));
    } else if (stage === 'body') request.body.resolve(graph('G /?&=中文'));
    else reply(request, graph('G /?&=中文'));
    await flush();
    assert.equal(snapshot(), before);
    assertLocked();
    fire('refresh'); await flush();
    assert.equal(requests.length, 1, 'Lock must clear the in-memory credential and query');
    assert.equal(snapshot(), before);
  },
  async more_refresh() {
    const id = await initialTask();
    fire('load-more');
    const oldMore = requests.at(-1);
    expectEvents(oldMore, id, 'old /?&=中文');
    assert.equal(nodes['load-more'].disabled, true);
    // Refresh uses the committed query/token, even if unsubmitted form inputs changed.
    nodes.kind.value = 'graph'; nodes.key.value = 'unsubmitted'; nodes.token.value = 'unsubmitted';
    fire('refresh');
    assert.equal(oldMore.options.signal.aborted, true);
    const fresh = requests.at(-1);
    expectTask(fresh, id);
    assert.notEqual(fresh.options.signal, oldMore.options.signal);
    reply(fresh, task(id, 2)); await flush();
    const freshEvents = requests.at(-1);
    expectEvents(freshEvents, id);
    reply(freshEvents, page(['fresh'], 'fresh /?&=中文', 2)); await flush();
    let freshMore;
    if (stage === 'during') {
      fire('load-more');
      freshMore = requests.at(-1);
      expectEvents(freshMore, id, 'fresh /?&=中文');
      assert.equal(nodes['load-more'].disabled, true);
    }
    const before = snapshot();
    if (outcome === 'failure') oldMore.pending.reject(new Error('stale more failure'));
    else reply(oldMore, page(['stale'], 'stale cursor', 1));
    await flush();
    assert.equal(snapshot(), before, 'Old completion/finally must not alter the new state');
    if (stage === 'before') {
      fire('load-more');
      freshMore = requests.at(-1);
      expectEvents(freshMore, id, 'fresh /?&=中文', 'token-A');
      assert.equal(nodes['load-more'].disabled, true);
    }
    const count = requests.length;
    fire('load-more');
    assert.equal(requests.length, count, 'The new generation still owns its in-flight flag');
    reply(freshMore, page(['fresh-next'], 'next /?&=中文', 3)); await flush();
    assert.deepEqual(eventIds(), ['fresh', 'fresh-next']);
    assert.equal(nodes['load-more'].disabled, false);
    fire('load-more');
    expectEvents(requests.at(-1), id, 'next /?&=中文');
    reply(requests.at(-1), page([], null, 3)); await flush();
    assert.equal(nodes['load-more'].hidden, true);
  },
  async more_lock() {
    await initialTask();
    fire('load-more');
    const more = requests.at(-1);
    fire('clear'); assertLocked();
    assert.equal(more.options.signal.aborted, true);
    const before = snapshot();
    if (outcome === 'failure') more.pending.reject(new Error('late load more failure'));
    else reply(more, page(['stale'], 'stale cursor'));
    await flush();
    assert.equal(snapshot(), before);
  },
  async pagination() {
    const id = 'Task <img src=x> /?&=中文';
    const first = submit('task', id);
    nodes.kind.value = 'graph'; nodes.key.value = 'unsubmitted'; nodes.token.value = 'other';
    reply(first, task(id)); await flush();
    const firstEvents = requests.at(-1);
    expectEvents(firstEvents, id);
    assert.equal(firstEvents.options.signal, first.options.signal);
    reply(firstEvents, page(['event-1', '<script>event-2</script>'], 'cursor /?&=中文')); await flush();
    assert.ok(nodes.result.textContent.includes(id));
    assert.deepEqual(eventIds(), ['event-1', '<script>event-2</script>']);
    assert.equal(nodes.credential.hidden, true);
    assert.equal(nodes.clear.hidden, false);
    assert.equal(nodes.refresh.hidden, false);
    fire('load-more');
    const more = requests.at(-1);
    expectEvents(more, id, 'cursor /?&=中文');
    const count = requests.length;
    fire('load-more');
    assert.equal(requests.length, count, 'Same-generation pagination must not overlap');
    assert.equal(nodes['load-more'].disabled, true);
    reply(more, page(['event-3'], 'last cursor', 2)); await flush();
    assert.deepEqual(eventIds(), ['event-1', '<script>event-2</script>', 'event-3']);
    assert.equal(nodes['load-more'].disabled, false);
    assert.equal(nodes.updated.textContent, 'Events read at task version 2');
    fire('load-more');
    expectEvents(requests.at(-1), id, 'last cursor');
    reply(requests.at(-1), page(['event-4'], null, 3)); await flush();
    assert.deepEqual(eventIds(), ['event-1', '<script>event-2</script>', 'event-3', 'event-4']);
    assert.equal(nodes['load-more'].hidden, true);
    assert.equal(nodes['load-more'].disabled, false);
    const done = requests.length;
    fire('load-more');
    assert.equal(requests.length, done);
  },
  async graph_success() {
    const id = '<img src=x> /?&=中文';
    const request = submit('graph', id);
    assert.equal(new URL(request.url, 'http://console.invalid').searchParams.get('graph_id'), id);
    reply(request, graph(id)); await flush();
    assert.ok(nodes.result.textContent.includes('Graph ' + id));
    assert.ok(nodes.result.textContent.includes('<b>node</b>'));
    const descendants = node => node.childNodes.flatMap(child => [child, ...descendants(child)]);
    const tags = descendants(nodes.result).map(node => node.tagName);
    assert.ok(tags.includes('svg') && tags.includes('rect') && tags.includes('marker'));
    // XSS: malicious graph/node names must stay text, never become elements.
    for (const bad of ['img', 'b', 'script', 'iframe', 'a']) {
      assert.ok(!tags.includes(bad), 'operator value created <' + bad + '> element');
    }
    const attrs = descendants(nodes.result).flatMap(node => Object.keys(node.attributes || {}));
    assert.ok(!attrs.some(name => /^on/i.test(name)), 'operator value created event-handler attribute');
    const groups = descendants(nodes.result).filter(node => node.tagName === 'g');
    assert.equal(groups[0].attributes.class, 'node status-completed');
    assert.ok(nodes.result.textContent.includes('missing nodes'));
    assert.equal(nodes.message.textContent, 'Loaded 1 nodes.');
    assert.equal(nodes['load-more'].hidden, true);
    assert.equal(requests.length, 1);
  },
  async graph_diamond() {
    const request = submit('graph', 'diamond');
    reply(request, diamondGraph('diamond')); await flush();
    const descendants = node => node.childNodes.flatMap(child => [child, ...descendants(child)]);
    const all = descendants(nodes.result);
    const rects = all.filter(node => node.tagName === 'rect');
    assert.equal(rects.length, 8);
    const xs = rects.map(rect => Number(rect.attributes.x));
    assert.ok(xs[0] < xs[1] && xs[1] === xs[2] && xs[2] < xs[3], 'diamond layers by longest chain');
    assert.ok(xs[6] > xs[3], 'join node layers by longest, not shortest, parent chain');
    assert.ok(xs[4] === xs[5] && xs[5] === xs[7] && xs[7] > xs[6], 'cycle and downstream in final anomaly column');
    const edges = all.filter(node => node.tagName === 'path' && node.attributes.class === 'edge');
    assert.equal(edges.length, 9);
    const classes = all.filter(node => node.tagName === 'g')
      .map(node => node.attributes.class);
    assert.deepEqual(classes, [
      'node status-completed', 'node status-active', 'node status-failed',
      'node status-wait', 'node status-cancelled', 'node status-wait',
      'node status-wait', 'node status-wait'
    ]);
    assert.ok(nodes.result.textContent.includes('could not be layered'));
    assert.equal(nodes.message.textContent, 'Loaded 8 nodes.');
  },
  async active_errors() {
    const rejected = submit('task', 'rejected');
    reply(rejected, {}, 401); await flush();
    assert.equal(nodes.message.textContent, 'Operator token rejected.');
    assert.equal(nodes.result.textContent, 'No snapshot is available.');
    const aborted = submit('graph', 'aborted');
    const error = new Error('Must not display abort'); error.name = 'AbortError';
    aborted.pending.reject(error); await flush();
    assert.equal(nodes.message.textContent, 'Loading snapshot…');
    assert.equal(nodes.result.childNodes.length, 0);
    await initialTask('retry');
    fire('load-more');
    requests.at(-1).pending.reject(error); await flush();
    assert.equal(nodes.message.textContent, 'Snapshot loaded.');
    assert.equal(nodes['load-more'].disabled, false);
    fire('load-more');
    expectEvents(requests.at(-1), 'retry', 'old /?&=中文');
    reply(requests.at(-1), page([], null)); await flush();
  }
};

(async () => {
  assert.ok(scenarios[scenario], 'Unknown scenario');
  await scenarios[scenario]();
  await flush();
  console.log('ok ' + scenario);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class ConsoleGenerationTests(unittest.TestCase):
    def run_scenario(self, scenario, **options):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is not installed")
        completed = subprocess.run(
            [node, "--unhandled-rejections=strict", "-e", HARNESS],
            input=json.dumps(dict(source=ASSETS["/console.js"][0].decode("utf-8"),
                                  scenario=scenario, **options)),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(completed.stdout.strip(), f"ok {scenario}")

    def check_interrupted_lookup(self, action, queryKind, phase="snapshot"):
        for stage in ("fetch", "body"):
            outcomes = ("success", "failure", "abort", "unauthorized") if stage == "fetch" else (
                "success", "failure", "abort"
            )
            for outcome in outcomes:
                with self.subTest(action=action, kind=queryKind, phase=phase, stage=stage, outcome=outcome):
                    self.run_scenario("interrupted_lookup", action=action, queryKind=queryKind,
                                      phase=phase, stage=stage, outcome=outcome)

    def test_refresh_during_task_and_graph_lookup_ignores_all_old_outcomes(self):
        for queryKind in ("task", "graph"):
            self.check_interrupted_lookup("refresh", queryKind)
        self.check_interrupted_lookup("refresh", "task", "events")

    def test_new_submit_during_graph_lookup_aborts_and_ignores_old_headers_and_body(self):
        self.check_interrupted_lookup("submit", "graph")

    def test_lock_during_task_and_events_aborts_and_ignores_all_old_outcomes(self):
        for phase in ("snapshot", "events"):
            self.check_interrupted_lookup("lock", "task", phase)

    def test_lock_then_new_token_keeps_old_and_new_authorization_separate(self):
        for phase in ("snapshot", "events"):
            self.check_interrupted_lookup("new_token", "task", phase)

    def test_invalid_submit_preserves_active_query_token_and_loading_state(self):
        for phase in ("snapshot", "events", "more"):
            for invalidField in ("id", "token", "kind"):
                with self.subTest(phase=phase, invalidField=invalidField):
                    self.run_scenario("invalid_lookup", phase=phase, invalidField=invalidField)

    def test_load_more_failure_preserves_cursor_and_allows_same_generation_retry(self):
        for stage in ("fetch", "body"):
            with self.subTest(stage=stage):
                self.run_scenario("more_retry", stage=stage)

    def test_current_lookup_and_events_errors_preserve_rendered_task_snapshot(self):
        for queryKind, phase in (("task", "snapshot"), ("graph", "snapshot"),
                                ("task", "events"), ("task", "more")):
            for outcome, stage in (("unauthorized", "fetch"), ("failure", "fetch"), ("failure", "body")):
                with self.subTest(kind=queryKind, phase=phase, outcome=outcome, stage=stage):
                    self.run_scenario("current_errors", queryKind=queryKind, phase=phase,
                                      outcome=outcome, stage=stage)

    def test_new_query_ignores_old_task_response_and_body(self):
        for stage in ("fetch", "body"):
            with self.subTest(stage=stage):
                self.run_scenario("reordered_tasks", stage=stage)

    def test_new_query_ignores_old_events_and_errors(self):
        for outcome in ("success", "failure"):
            with self.subTest(outcome=outcome):
                self.run_scenario("stale_events", outcome=outcome)

    def test_lock_ignores_pending_graph_success(self):
        for stage in ("fetch", "body"):
            with self.subTest(stage=stage):
                self.run_scenario("graph_lock", stage=stage, outcome="success")

    def test_lock_ignores_pending_graph_failure(self):
        for stage in ("fetch", "body"):
            with self.subTest(stage=stage):
                self.run_scenario("graph_lock", stage=stage, outcome="failure")

    def test_refresh_ignores_old_load_more_success_and_finally(self):
        for stage in ("before", "during"):
            with self.subTest(stage=stage):
                self.run_scenario("more_refresh", stage=stage, outcome="success")

    def test_refresh_ignores_old_load_more_failure_and_finally(self):
        for stage in ("before", "during"):
            with self.subTest(stage=stage):
                self.run_scenario("more_refresh", stage=stage, outcome="failure")

    def test_lock_ignores_old_load_more_and_finally(self):
        for outcome in ("success", "failure"):
            with self.subTest(outcome=outcome):
                self.run_scenario("more_lock", outcome=outcome)

    def test_task_pagination_preserves_snapshots_and_excludes_duplicate_loads(self):
        self.run_scenario("pagination")

    def test_graph_renders_operator_values_as_text(self):
        self.run_scenario("graph_success")

    def test_graph_svg_layers_diamond_statuses_and_cycle(self):
        self.run_scenario("graph_diamond")

    def test_active_errors_and_silent_abort_allow_pagination_retry(self):
        self.run_scenario("active_errors")
