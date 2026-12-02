/* ==========================================================================
 * ChemData Review Workbench — DSH browser half
 * ==========================================================================
 * Classic browser script (no ESM, no JSX, no build step). Loaded by the DSH
 * Web GUI through `window.__ModuleLoader__.load(...)`; the factory runs once
 * and returns the plugin object ({ inject, apply }). Only `react` is required.
 *
 * Host communication (Connection RPC, channel `/chemdata`):
 *   ctx.connection.rpc.call('/chemdata', '<endpoint>', payload, signal)
 *     -> { ok: true, value } | { ok: false, error: { code, message, details } }
 *
 * Endpoints consumed by this file (the Host half implements them):
 *   reviews/list   { }                                  -> { papers: [ {paperId, title?, doi?, journal?, year?,
 *                                                                       experimentCount?, confirmedCount?, sourceAvailable?, sourceLabel?} ] }
 *   review/get     { paperId }                          -> ReviewPackage | { package } | { reviewPackage }
 *   review/apply   ReviewEvent                          -> { accepted, revision } (+ ack fields, optional stats)
 *   review/reopen  { paperId, target }                  -> { revision? }                    (optional)
 *   review/stats   { paperId }                          -> stats                           (optional; client computes its own)
 *   render/template{ reactionSmiles, width? }           -> { svg } | { svgText } | { dataUrl } | '<svg...>'
 *   chem/validate  { input }                            -> { valid, canonicalSmiles, formula, stereo?, error? }
 *   export         { paperId, runId, revision, ... }    -> { content, filename, mimeType }
 *   document/text  { paperId, page }                    -> { text }                       (optional; page evidence)
 *
 * When `connection` is absent (page opened outside DSH) the workbench renders
 * the embedded p05 demo package and shows a persistent MOCK banner; RPC
 * failures additionally raise the host-unavailable state with a retry.
 *
 * Test/preview hooks (only active when the global function exists):
 *   globalThis.__CHEMDATA_TEST_HOOK__({ format, evidence, grouping, vrph,
 *     reducers, keymap, mock, state, render })
 *   window.__CHEMDATA_H__ (optional element-factory override used by tests/ui/preview.html)
 * ========================================================================== */
window.__ModuleLoader__.load({
  id: 'dsh-plugin-chemdata',factory: function (require) {
    'use strict';
    var React = require('react');
    var h = (typeof window !== 'undefined' && typeof window.__CHEMDATA_H__ === 'function')
      ? window.__CHEMDATA_H__
      : React.createElement;
    var PANEL_ID = 'chemdata-review';
    var PANEL_LABEL = 'ChemData Review';
    var RPC_CHANNEL = '/chemdata';
    var moduleContext = { current: null };
    var ERROR_CATEGORIES = [
      'stereochemistry', 'condition_inheritance', 'scope_semantics', 'yield_qualifier','structure_misassignment', 'missing_experiment', 'competing_pathway',
      'evidence_misalignment', 'format', 'other',
    ];
    var CONDITION_FIELDS = ['temperature', 'time', 'solvent', 'concentration', 'equivalents'];
    var FIELD_LABELS = {
      yield: 'yield',temperature: 'temperature',time: 'time',solvent: 'solvent',
      concentration: 'concentration',equivalents: 'reagents / equivalents',productSmiles: 'product structure',reactionSmiles: 'template reaction SMILES',
    };
    /* ---------------------------------------------------------------- utils */
    function messageOf(error) {
      if (error === null || error === undefined) return 'unknown error';
      if (typeof error === 'string') return error;
      if (typeof error.message === 'string' && error.message) return error.message;
      try { return JSON.stringify(error); } catch (_err) { return String(error); }
    }
    function cloneJson(value) {
      return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
    }
    function uniqueStrings(values) {
      var out = [];
      for (var i = 0; i < values.length; i += 1) {
        if (out.indexOf(values[i]) === -1) out.push(values[i]);
      }
      return out;
    }
    function pad2(n) {
      return n < 10 ? '0' + n : String(n);
    }
    function formatNumber(value) {
      if (typeof value !== 'number' || !isFinite(value)) return '—';
      return String(value);
    }
    function sanitizeId(text) {
      return String(text === undefined || text === null ? 'x' : text).replace(/[^A-Za-z0-9_.:-]/g, '-');
    }
    /* =========================================================================
     * SECTION 1 — formatting (measures, qualifiers, durations, status)
     * ========================================================================= */
    var format = {};
    /** Normalise a unit token without inventing precision. */
    format.normalizeUnit = function (unit) {
      if (!unit) return null;
      var text = String(unit).trim();
      if (text === '℃' || text === 'C' || text === '°C') return '°C';
      if (text === 'M') return 'mol/L';
      if (text === 'hr' || text === 'hrs') return 'h';
      return text;
    };
    /**
     * Render one reported measure. The qualifier is NEVER collapsed:
     * `<10%` renders as `<10%` with parsed value 10 and operator '<'.
     * @returns {{text:string, parsed:number|null, operator:string|null, unit:string|null,
     *            qualifier:boolean, notReported:boolean, raw:string}}
     */
    format.measureText = function (measure) {
      if (!measure || typeof measure !== 'object') {
        return { text: '—', parsed: null, operator: null, unit: null, qualifier: false, notReported: false, raw: '' };
      }
      var raw = typeof measure.raw === 'string' ? measure.raw : '';
      var operator = typeof measure.operator === 'string' ? measure.operator : '=';
      var unit = measure.unit ? format.normalizeUnit(measure.unit) : null;
      var parsed = typeof measure.value === 'number' && isFinite(measure.value) ? measure.value : null;
      if (operator === 'not_reported') {
        return { text: raw || 'not reported', parsed: null, operator: operator, unit: unit, qualifier: true, notReported: true, raw: raw };
      }
      if (parsed === null) {
        return { text: raw || '—', parsed: null, operator: operator, unit: unit, qualifier: operator !== '=', notReported: false, raw: raw };
      }
      var amount = formatNumber(parsed) + (unit === '%' ? '%' : unit ? ' ' + unit : '');
      var text;
      if (operator === '=' || operator === '') text = amount;
      else if (operator === '<' || operator === '>') text = operator + amount;
      else if (operator === '<=' || operator === '>=') text = operator + amount;
      else if (operator === '~') text = '~' + amount;
      else if (operator === 'range' && measure.range) {
        text = formatNumber(measure.range.min) + '–' + formatNumber(measure.range.max) + (unit === '%' ? '%' : unit ? ' ' + unit : '');
      } else text = raw || amount;
      return { text: text, parsed: parsed, operator: operator, unit: unit, qualifier: operator !== '=', notReported: false, raw: raw };
    };
    /** Raw string for one condition field, exactly as the package records it. */
    format.conditionText = function (conditions, field) {
      var c = conditions || {};
      if (field === 'temperature') return format.measureText(c.temperature).text;
      if (field === 'time') return format.measureText(c.time).text;
      if (field === 'concentration') return format.measureText(c.concentration).text;
      if (field === 'solvent') {
        var solvents = Array.isArray(c.solvent) ? c.solvent : [];
        if (!solvents.length) return '—';
        return solvents.map(function (entry) {
          return entry && entry.name ? (entry.ratio ? entry.name + ' (' + entry.ratio + ')' : entry.name) : '—';
        }).join(' / ');
      }
      if (field === 'equivalents') {
        var equivalents = Array.isArray(c.equivalents) ? c.equivalents : [];
        if (equivalents.length) {
          return equivalents.map(function (entry) {
            var amount = entry && entry.amount ? format.measureText(entry.amount).text : '';
            return (entry && entry.species ? entry.species : 'unassigned') + (amount ? ' · ' + amount : '');
          }).join(' + ');
        }
        if (c.other && typeof c.other.reagentsRaw === 'string' && c.other.reagentsRaw) return c.other.reagentsRaw;
        return '—';
      }
      return '—';
    };
    /** Signature used by the conditional grouping of table rows. */
    format.conditionSignature = function (conditions) {
      return [
        format.conditionText(conditions, 'temperature'),format.conditionText(conditions, 'time'),format.conditionText(conditions, 'solvent'),
        format.conditionText(conditions, 'concentration'),format.conditionText(conditions, 'equivalents'),
      ].join(' | ');
    };
    /** Duration for the live review timer: `6m 04s`, `1h 02m`. */
    format.formatDuration = function (elapsedMs) {
      var total = Math.max(0, Math.floor((elapsedMs || 0) / 1000));
      var hours = Math.floor(total / 3600);
      var minutes = Math.floor((total % 3600) / 60);
      var seconds = total % 60;
      if (hours > 0) return hours + 'h ' + pad2(minutes) + 'm';
      return minutes + 'm ' + pad2(seconds) + 's';
    };
    format.formatVrph = function (vrph) {
      return (typeof vrph === 'number' && isFinite(vrph) ? vrph.toFixed(1) : '0.0') + ' /h';
    };
    /**
     * Parse a yield cell verbatim. The raw text is always preserved; a parsed
     * measure is produced only for an unambiguously numeric/qualified cell.
     */
    format.parseYieldRaw = function (raw) {
      var text = raw === null || raw === undefined ? '' : String(raw).trim();
      if (!text) return { raw: text, measure: { raw: text, operator: 'not_reported' }, note: 'empty cell — recorded as not reported' };
      if (/^n\.?r\.?$/i.test(text) || /^n\.?d\.?$/i.test(text)) {
        return { raw: text, measure: { raw: text, operator: 'not_reported' }, note: 'not reported by the source' };
      }
      var match = /^(<=|>=|<|>|~)?\s*(-?[0-9]+(?:\.[0-9]+)?)\s*%$/.exec(text);
      if (match) {
        return {
          raw: text,measure: { raw: text, value: Number(match[2]), operator: match[1] || '=', unit: '%' },note: match[1] ? 'qualified value — kept as ' + text : '',
        };
      }
      return { raw: text, measure: { raw: text }, note: 'unparsed — the raw cell is stored verbatim' };
    };
    /** Parse a condition cell; unknown text stays verbatim with value null. */
    format.parseMeasureRaw = function (raw, defaultUnit) {
      var text = raw === null || raw === undefined ? '' : String(raw).trim();
      if (!text) return null;
      var match = /^(<=|>=|<|>|~)?\s*(-?[0-9]+(?:\.[0-9]+)?)\s*(°C|℃|C|h|hrs?|min|d|mol\/L|M|%|equiv)?/i.exec(text);
      if (!match) return { raw: text, value: null, operator: 'not_reported', unit: null, unparsed: true };
      var unit = format.normalizeUnit(match[3] || defaultUnit);
      var value = Number(match[2]);
      var note = '';
      if (unit === 'd') { value = value * 24; unit = 'h'; note = 'converted from days to hours'; }
      var rest = text.slice(match[0].length).trim();
      return {
        raw: text,value: value,operator: match[1] || '=',unit: unit,
        ...(rest ? { note: (note ? note + '; ' : '') + 'extra text kept verbatim' } : {}),
      };
    };
    /** Patch (a partial field-value object) for one inline edit. */
    format.buildFieldPatch = function (field, raw) {
      var text = raw === null || raw === undefined ? '' : String(raw);
      if (field === 'yield') {
        var parsed = format.parseYieldRaw(text);
        return { yield: { raw: text, measure: parsed.measure } };
      }
      if (field === 'temperature') return { temperature: format.parseMeasureRaw(text, '°C') };
      if (field === 'time') return { time: format.parseMeasureRaw(text, 'h') };
      if (field === 'concentration') return { concentration: format.parseMeasureRaw(text, 'mol/L') };
      if (field === 'solvent') return { solvent: text.trim() ? [{ name: text.trim() }] : [] };
      if (field === 'equivalents') return { otherRaw: text };
      return {};
    };
    var STATUS_META = {
      machine: { label: 'machine', cls: 'machine' },imported: { label: 'imported', cls: 'machine' },needs_review: { label: 'needs review', cls: 'review' },
      human_confirmed: { label: 'confirmed', cls: 'confirmed' },human_rejected: { label: 'rejected', cls: 'rejected' },deferred: { label: 'deferred', cls: 'deferred' },
    };
    format.statusMeta = function (status) {
      return STATUS_META[status] || { label: status || 'unknown', cls: 'machine' };
    };
    /* =========================================================================
     * SECTION 2 — evidence anchors (page | seed row | missing)
     * ========================================================================= */
    var evidence = {};
    evidence.anchorKind = function (anchor) {
      if (!anchor || typeof anchor !== 'object') return 'none';
      if (Number.isInteger(anchor.page) && anchor.page > 0) return 'page';
      if (anchor.sheet || anchor.row || anchor.cell || anchor.entry) return 'seed-row';
      if (anchor.sourcePath) return 'seed-row';
      return 'invalid';
    };
    evidence.refsForField = function (experiment, outcome, field) {
      var refs = [];
      if ((field === 'yield' || field === 'productSmiles') && outcome && Array.isArray(outcome.evidenceRefs)) {
        refs = outcome.evidenceRefs;
      } else if (experiment && Array.isArray(experiment.evidenceRefs)) {
        refs = experiment.evidenceRefs;
      }
      if (!refs.length && experiment && Array.isArray(experiment.evidenceRefs)) refs = experiment.evidenceRefs;
      return refs;
    };
    /**
     * Choose how the evidence column renders:
     *  page      = anchor.page is present (page-level proof)
     *  seed-row  = structured provenance locator (never page-level proof)
     *  unusable  = an anchor exists but carries no supported locator
     *  missing   = no evidence reference at all (explicit warning state)
     */
    evidence.selectEvidence = function (state, refs) {
      var list = Array.isArray(refs) ? refs : [];
      var byId = state && state.index && state.index.evidenceById ? state.index.evidenceById : {};
      var evidenceRecord = null;
      var evidenceId = null;
      for (var i = 0; i < list.length; i += 1) {
        if (byId[list[i]]) { evidenceRecord = byId[list[i]]; evidenceId = list[i]; break; }
      }
      if (!evidenceRecord) {
        return {
          mode: 'missing', evidenceId: null, refs: list,reason: list.length ? 'referenced evidence is not present in the package' : 'no evidence reference recorded',
        };
      }
      var anchor = evidenceRecord.anchor || {};
      var kind = evidence.anchorKind(anchor);
      if (kind === 'page') {
        return {
          mode: 'page', evidenceId: evidenceId, evidence: evidenceRecord, anchor: anchor,page: anchor.page, bbox: anchor.bbox || null,
          quote: typeof evidenceRecord.quote === 'string' ? evidenceRecord.quote : '',text: typeof evidenceRecord.text === 'string' ? evidenceRecord.text : '',
        };
      }
      if (kind === 'seed-row') {
        return {
          mode: 'seed-row', evidenceId: evidenceId, evidence: evidenceRecord, anchor: anchor,
          sheet: anchor.sheet || null, row: anchor.row || null, entry: anchor.entry || null,sourcePath: anchor.sourcePath || null, cell: anchor.cell || null,
          text: typeof evidenceRecord.text === 'string' ? evidenceRecord.text : '',
        };
      }
      return { mode: 'unusable', evidenceId: evidenceId, evidence: evidenceRecord, anchor: anchor, reason: 'anchor has no page or structured locator' };
    };
    evidence.seedRowSummary = function (selection) {
      if (!selection || selection.mode !== 'seed-row') return '';
      var parts = ['Seed row anchor'];
      if (selection.sheet) parts.push(selection.sheet);
      if (selection.row) parts.push('row ' + selection.row);
      if (selection.entry) parts.push('entry ' + selection.entry);
      if (selection.cell) parts.push('cell ' + selection.cell);
      return parts.join(' · ');
    };
    /* =========================================================================
     * SECTION 3 — grouping (conditional row grouping, shared conditions)
     * ========================================================================= */
    var grouping = {};
    /**
     * Collapse consecutive items sharing an identical key into one group when
     * the run is at least `minRun` (default 3) long. Shorter runs stay as rows.
     * @returns {Array<{type:'group',key,count,items,start,end}|{type:'row',item,index}>}
     */
    grouping.groupConsecutive = function (items, keyFn, minRun) {
      var list = Array.isArray(items) ? items : [];
      var threshold = typeof minRun === 'number' && minRun > 0 ? minRun : 3;
      var out = [];
      var i = 0;
      while (i < list.length) {
        var key = keyFn(list[i], i);
        var j = i + 1;
        while (j < list.length && keyFn(list[j], j) === key) j += 1;
        var count = j - i;
        if (count >= threshold) {
          out.push({ type: 'group', key: key, count: count, items: list.slice(i, j), start: i, end: j - 1 });
        } else {
          for (var k = i; k < j; k += 1) out.push({ type: 'row', item: list[k], index: k });
        }
        i = j;
      }
      return out;
    };
    /* =========================================================================
     * SECTION 4 — verification rate (VRPH)
     * ========================================================================= */
    var vrph = {};
    /**
     * `confirmed / hours`. Elapsed time is floored at one minute so a very
     * fast first confirmation cannot report an infinite rate.
     */
    vrph.compute = function (confirmed, elapsedMs) {
      var hours = Math.max(0, Number(elapsedMs) || 0) / 3600000;
      var denominator = Math.max(hours, 1 / 60);
      var rate = confirmed > 0 ? confirmed / denominator : 0;
      return Math.round(rate * 10) / 10;
    };
    vrph.computeStats = function (state, now) {
      var total = state && Array.isArray(state.experiments) ? state.experiments.length : 0;
      var confirmed = 0;
      var rejected = 0;
      var deferred = 0;
      var machine = 0;
      var perCategory = {};
      var events = state && Array.isArray(state.events) ? state.events : [];
      var i;
      for (i = 0; i < total; i += 1) {
        var experiment = state.experiments[i];
        var status = (state.statuses && state.statuses[experiment.experimentId]) || experiment.status;
        if (status === 'human_confirmed') confirmed += 1;
        else if (status === 'human_rejected') rejected += 1;
        else if (status === 'deferred') deferred += 1;
        else machine += 1;
      }
      for (i = 0; i < events.length; i += 1) {
        var category = events[i] && events[i].errorCategory;
        if (category) perCategory[category] = (perCategory[category] || 0) + 1;
      }
      var startedAt = state && state.startedAt ? state.startedAt : (now || Date.now());
      var elapsedMs = Math.max(0, (now || Date.now()) - startedAt);
      return {
        total: total,confirmed: confirmed,rejected: rejected,deferred: deferred,
        machine: machine,pending: Math.max(0, total - confirmed - rejected - deferred),perCategory: perCategory,elapsedMs: elapsedMs,
        vrph: vrph.compute(confirmed, elapsedMs),startedAt: startedAt,
      };
    };
    /* =========================================================================
     * SECTION 5 — state helpers (normalisation, derived values)
     * ========================================================================= */
    function normalizePackage(value) {
      if (!value || typeof value !== 'object') throw new Error('Review package is empty or not an object');
      var pkg = value.package || value.reviewPackage || value;
      if (!pkg || typeof pkg !== 'object') throw new Error('Review package payload has no package object');
      if (!Array.isArray(pkg.experiments)) throw new Error('Review package has no experiments array');
      if (pkg.schemaVersion && pkg.schemaVersion !== '0.1.0') {
        throw new Error('Unsupported ReviewPackage schemaVersion ' + pkg.schemaVersion + ' (workbench expects 0.1.0)');
      }
      return pkg;
    }
    var state = {};
    state.createReviewState = function (pkg, options) {
      var now = options && options.now ? options.now : Date.now();
      var experiments = (Array.isArray(pkg.experiments) ? pkg.experiments : []).slice().sort(function (a, b) {
        var an = parseFloat(a.entryLabel);
        var bn = parseFloat(b.entryLabel);
        if (isFinite(an) && isFinite(bn) && an !== bn) return an - bn;
        return String(a.entryLabel).localeCompare(String(b.entryLabel));
      });
      var outcomesByExp = {};
      var primaryOutcomeByExp = {};
      var competingByExp = {};
      (Array.isArray(pkg.outcomes) ? pkg.outcomes : []).forEach(function (outcome) {
        if (!outcome || !outcome.experimentId) return;
        if (!outcomesByExp[outcome.experimentId]) outcomesByExp[outcome.experimentId] = [];
        outcomesByExp[outcome.experimentId].push(outcome);
        if (outcome.role === 'competing') {
          if (!competingByExp[outcome.experimentId]) competingByExp[outcome.experimentId] = [];
          competingByExp[outcome.experimentId].push(outcome);
        } else if (!primaryOutcomeByExp[outcome.experimentId]) {
          primaryOutcomeByExp[outcome.experimentId] = outcome;
        }
      });
      var evidenceById = {};
      (Array.isArray(pkg.evidence) ? pkg.evidence : []).forEach(function (record) {
        if (record && record.evidenceId) evidenceById[record.evidenceId] = record;
      });
      var templatesById = {};
      (Array.isArray(pkg.templates) ? pkg.templates : []).forEach(function (template) {
        if (template && template.templateId) templatesById[template.templateId] = template;
      });
      var flagsById = {};
      (Array.isArray(pkg.flags) ? pkg.flags : []).forEach(function (flag) {
        if (flag && flag.flagId) flagsById[flag.flagId] = flag;
      });
      return {
        schemaVersion: '0.1.0',paperId: pkg.paperId,runId: pkg.runId,revision: pkg.revision || 1,
        reviewRevision: pkg.revision || 1,meta: pkg.meta || {},provenance: pkg.provenance || null,coverage: Array.isArray(pkg.coverage) ? pkg.coverage : [],
        templates: Array.isArray(pkg.templates) ? pkg.templates : [],experiments: experiments,outcomes: Array.isArray(pkg.outcomes) ? pkg.outcomes : [],
        evidence: Array.isArray(pkg.evidence) ? pkg.evidence : [],flags: Array.isArray(pkg.flags) ? pkg.flags : [],index: {
          outcomesByExp: outcomesByExp,primaryOutcomeByExp: primaryOutcomeByExp,competingByExp: competingByExp,evidenceById: evidenceById,
          templatesById: templatesById,flagsById: flagsById,
        },focus: { index: experiments.length ? 0 : -1, field: 'yield' },statuses: {},fieldEdits: {},
        pending: {},events: [],startedAt: now,
      };
    };
    state.pendingForExperiment = function (reviewState, experimentId) {
      var pending = reviewState && reviewState.pending ? reviewState.pending : {};
      var out = [];
      Object.keys(pending).forEach(function (eventId) {
        if (pending[eventId].experimentId === experimentId) out.push(pending[eventId]);
      });
      return out;
    };
    state.statusOf = function (reviewState, experiment) {
      if (!experiment) return 'machine';
      if (reviewState && reviewState.statuses && reviewState.statuses[experiment.experimentId]) {
        return reviewState.statuses[experiment.experimentId];
      }
      return experiment.status || 'machine';
    };
    state.primaryOutcome = function (reviewState, experiment) {
      if (!reviewState || !experiment) return null;
      return reviewState.index.primaryOutcomeByExp[experiment.experimentId] || null;
    };
    state.effectiveConditions = function (reviewState, experiment) {
      var base = (experiment && experiment.conditions) || {};
      var edits = reviewState && reviewState.fieldEdits ? reviewState.fieldEdits[experiment.experimentId] : null;
      if (!edits) return base;
      var out = Object.assign({}, base);
      if (edits.temperature !== undefined) out.temperature = edits.temperature;
      if (edits.time !== undefined) out.time = edits.time;
      if (edits.solvent !== undefined) out.solvent = edits.solvent;
      if (edits.concentration !== undefined) out.concentration = edits.concentration;
      if (edits.otherRaw !== undefined) {
        out.other = Object.assign({}, base.other, { reagentsRaw: edits.otherRaw });
      }
      return out;
    };
    state.effectiveYield = function (reviewState, experiment) {
      var outcome = state.primaryOutcome(reviewState, experiment);
      var edits = reviewState && reviewState.fieldEdits ? reviewState.fieldEdits[experiment.experimentId] : null;
      if (edits && edits.yield) {
        return {
          outcome: outcome,raw: edits.yield.raw,measure: edits.yield.measure,basis: outcome && outcome.yield ? outcome.yield.basis : null,
          edited: true,
        };
      }
      var recorded = outcome && outcome.yield ? outcome.yield : null;
      if (!recorded) return { outcome: outcome, raw: '', measure: null, basis: null, edited: false };
      return { outcome: outcome, raw: recorded.raw, measure: recorded.measure || null, basis: recorded.basis || null, edited: false };
    };
    state.effectiveProductSmiles = function (reviewState, experiment) {
      var edits = reviewState && reviewState.fieldEdits ? reviewState.fieldEdits[experiment.experimentId] : null;
      if (edits && edits.productSmiles) return edits.productSmiles;
      var outcome = state.primaryOutcome(reviewState, experiment);
      if (outcome && outcome.product && outcome.product.smiles) return { smiles: outcome.product.smiles };
      return null;
    };
    state.tableRows = function (reviewState) {
      var experiments = reviewState.experiments || [];
      var items = experiments.map(function (experiment, index) {
        var conditions = state.effectiveConditions(reviewState, experiment);
        return {
          experiment: experiment,index: index,conditions: conditions,yieldInfo: state.effectiveYield(reviewState, experiment),
          status: state.statusOf(reviewState, experiment),flags: (experiment.flags || []).map(function (flagId) {
            return reviewState.index.flagsById[flagId] || { flagId: flagId, severity: 'warning', message: flagId };
          }),competing: reviewState.index.competingByExp[experiment.experimentId] || [],
        };
      });
      var grouped = grouping.groupConsecutive(items, function (item) {
        return format.conditionSignature(item.conditions);
      }, 3);
      return grouped.map(function (entry, position) {
        if (entry.type === 'group') {
          return {
            type: 'group',key: 'group-' + position,count: entry.count,start: entry.items[0].index,
            end: entry.items[entry.items.length - 1].index,conditions: entry.items[0].conditions,items: entry.items,
          };
        }
        return { type: 'row', key: 'row-' + entry.index, item: entry.item };
      });
    };
    state.sharedConditions = function (reviewState) {
      var experiments = reviewState.experiments || [];
      if (!experiments.length) return [];
      return CONDITION_FIELDS.map(function (field) {
        var texts = experiments.map(function (experiment) {
          return format.conditionText(state.effectiveConditions(reviewState, experiment), field);
        });
        var unique = uniqueStrings(texts);
        return {
          field: field,label: FIELD_LABELS[field],text: unique.length === 1 ? unique[0] : null,variants: unique,
          same: unique.length === 1,count: texts.length,distinct: unique.length,
        };
      });
    };
    /* =========================================================================
     * SECTION 6 — reducers (pure; every human action returns { state, event })
     * ========================================================================= */
    var reducers = {};
    function eventTarget(reviewState, experiment, field) {
      var outcome = state.primaryOutcome(reviewState, experiment);
      if (field === 'yield' && outcome) return { kind: 'outcome', id: outcome.outcomeId, field: 'yield' };
      if (field === 'productSmiles' && outcome) return { kind: 'outcome', id: outcome.outcomeId, field: 'product' };
      if (CONDITION_FIELDS.indexOf(field) !== -1) {
        return { kind: 'experiment', id: experiment.experimentId, field: 'conditions' };
      }
      return { kind: 'experiment', id: experiment.experimentId, field: field };
    }
    function buildEvent(reviewState, spec) {
      var sequence = reviewState.events.length + 1;
      var event = {
        schemaVersion: '0.1.0',eventId: 'evt_' + sanitizeId(reviewState.runId || reviewState.paperId) + '_' + String(sequence).padStart(3, '0'),
        paperId: reviewState.paperId,runId: reviewState.runId,reviewRevision: spec.reviewRevision,target: spec.target,
        action: spec.action,actor: 'human',createdAt: new Date(spec.now || Date.now()).toISOString(),
      };
      if (spec.before !== undefined) event.before = spec.before;
      if (spec.after !== undefined) event.after = spec.after;
      if (spec.actorId) event.actorId = spec.actorId;
      if (typeof spec.elapsedMs === 'number' && isFinite(spec.elapsedMs)) event.elapsedMs = Math.max(0, Math.round(spec.elapsedMs));
      if (spec.note) event.note = spec.note;
      if (spec.errorCategory) event.errorCategory = spec.errorCategory;
      return event;
    }
    function snapshotOfField(reviewState, experiment, field) {
      if (!experiment) return null;
      if (field === 'yield') {
        var yieldInfo = state.effectiveYield(reviewState, experiment);
        return {
          kind: 'outcome',experimentId: experiment.experimentId,field: 'yield',raw: yieldInfo.raw,
          measure: yieldInfo.measure,basis: yieldInfo.basis,
        };
      }
      if (field === 'productSmiles') {
        var product = state.effectiveProductSmiles(reviewState, experiment);
        return { kind: 'outcome', experimentId: experiment.experimentId, field: 'product', product: product };
      }
      var conditions = state.effectiveConditions(reviewState, experiment);
      var value;
      if (field === 'solvent') value = conditions.solvent || null;
      else if (field === 'equivalents') value = conditions.equivalents || (conditions.other && conditions.other.reagentsRaw) || null;
      else value = conditions[field] || null;
      return { kind: 'experiment', experimentId: experiment.experimentId, field: field, value: value };
    }
    function advanceFocus(reviewState, delta) {
      if (!reviewState.experiments.length) return reviewState;
      var index = Math.max(0, Math.min(reviewState.experiments.length - 1, reviewState.focus.index + delta));
      return Object.assign({}, reviewState, {
        focus: { index: index, field: delta === 0 ? reviewState.focus.field : 'yield' },
      });
    }
    function appendEvent(reviewState, event, revision) {
      return Object.assign({}, reviewState, {
        events: reviewState.events.concat([event]),reviewRevision: revision,
      });
    }
    /**
     * Register an event as pending until the Host acks it: the UI may show a
     * "saving" state, but no status, progress or VRPH may advance on optimism.
     */
    function withPending(reviewState, event, descriptor) {
      var pending = Object.assign({}, reviewState.pending || {});
      pending[event.eventId] = Object.assign({
        eventId: event.eventId,action: event.action,priorFocus: reviewState.focus,queuedAt: event.createdAt,
      }, descriptor || {});
      return Object.assign({}, reviewState, { pending: pending });
    }
    function withoutPending(reviewState, eventId) {
      var pending = Object.assign({}, reviewState.pending || {});
      if (eventId) delete pending[eventId];
      return pending;
    }
    /** Deferred is an event-level UI status; every other status comes from the Host package. */
    function deriveStatusOverrides(reviewState, events) {
      var outcomeToExperiment = {};
      (reviewState.outcomes || []).forEach(function (outcome) {
        outcomeToExperiment[outcome.outcomeId] = outcome.experimentId;
      });
      var lastAction = {};
      (events || []).forEach(function (event) {
        if (!event || !event.target) return;
        var experimentId = event.target.kind === 'experiment'
          ? event.target.id
          : (event.target.kind === 'outcome' ? outcomeToExperiment[event.target.id] : null);
        if (experimentId) lastAction[experimentId] = event.action;
      });
      var overrides = {};
      Object.keys(lastAction).forEach(function (experimentId) {
        if (lastAction[experimentId] === 'defer') overrides[experimentId] = 'deferred';
      });
      return overrides;
    }
    reducers.focusEntry = function (reviewState, index, field) {
      if (!reviewState.experiments.length) return { state: reviewState, event: null };
      var clamped = Math.max(0, Math.min(reviewState.experiments.length - 1, index));
      return {
        state: Object.assign({}, reviewState, {
          focus: { index: clamped, field: field || reviewState.focus.field || 'yield' },
        }),event: null,
      };
    };
    reducers.focusMove = function (reviewState, delta) {
      return reducers.focusEntry(reviewState, reviewState.focus.index + delta, reviewState.focus.field);
    };
    reducers.confirm = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var field = reviewState.focus.field || 'yield';
      var before = snapshotOfField(reviewState, experiment, field);
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, field),action: 'confirm',before: before,after: before,
        reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,
      });
      var next = withPending(appendEvent(reviewState, event, revision), event, {
        experimentId: experiment.experimentId,field: field,
      });
      return { state: advanceFocus(next, 1), event: event };
    };
    reducers.reject = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var field = reviewState.focus.field || 'yield';
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, field),action: 'reject',before: snapshotOfField(reviewState, experiment, field),reviewRevision: revision,
        now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,errorCategory: opts.category || 'other',
        note: opts.note,
      });
      var next = withPending(appendEvent(reviewState, event, revision), event, {
        experimentId: experiment.experimentId,field: field,errorCategory: opts.category || 'other',
      });
      return { state: advanceFocus(next, 1), event: event };
    };
    reducers.defer = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, reviewState.focus.field || 'yield'),action: 'defer',
        before: snapshotOfField(reviewState, experiment, reviewState.focus.field || 'yield'),reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,
        actorId: opts.actorId,note: opts.note,
      });
      var next = withPending(appendEvent(reviewState, event, revision), event, {
        experimentId: experiment.experimentId,field: reviewState.focus.field || 'yield',
      });
      return { state: advanceFocus(next, 1), event: event };
    };
    reducers.next = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, reviewState.focus.field || 'yield'),action: 'next',reviewRevision: revision,now: opts.now,
        elapsedMs: opts.elapsedMs,actorId: opts.actorId,
      });
      var next = appendEvent(reviewState, event, revision);
      return { state: advanceFocus(next, 1), event: event };
    };
    reducers.editField = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var field = opts.field;
      var raw = opts.raw === null || opts.raw === undefined ? '' : String(opts.raw);
      var patch = format.buildFieldPatch(field, raw);
      if (!Object.keys(patch).length) return { state: reviewState, event: null };
      var revision = reviewState.reviewRevision;
      var outcome = state.primaryOutcome(reviewState, experiment);
      var before = snapshotOfField(reviewState, experiment, field);
      var after;
      if (field === 'yield') {
        var existingYield = outcome && outcome.yield ? outcome.yield : {};
        after = Object.assign({}, existingYield, { raw: raw, measure: patch.yield.measure });
      } else {
        var conditions = cloneJson(state.effectiveConditions(reviewState, experiment));
        if (field === 'temperature') conditions.temperature = patch.temperature;
        else if (field === 'time') conditions.time = patch.time;
        else if (field === 'concentration') conditions.concentration = patch.concentration;
        else if (field === 'solvent') conditions.solvent = patch.solvent;
        else if (field === 'equivalents') {
          conditions.other = Object.assign({}, conditions.other, { reagentsRaw: raw });
        }
        after = conditions;
      }
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, field),action: 'edit',before: before,after: after,
        reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,
        note: opts.note,
      });
      var edits = Object.assign({}, reviewState.fieldEdits[experiment.experimentId] || {}, patch);
      var allEdits = Object.assign({}, reviewState.fieldEdits);
      allEdits[experiment.experimentId] = edits;
      var priorEdits = reviewState.fieldEdits[experiment.experimentId];
      var next = withPending(Object.assign({}, reviewState, { fieldEdits: allEdits }), event, {
        experimentId: experiment.experimentId,field: field,undo: { fieldEdits: priorEdits === undefined ? null : priorEdits },
      });
      return { state: appendEvent(next, event, revision), event: event };
    };
    reducers.editProduct = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var canonical = opts.smiles ? String(opts.smiles) : '';
      if (!canonical) return { state: reviewState, event: null };
      var revision = reviewState.reviewRevision;
      var before = snapshotOfField(reviewState, experiment, 'productSmiles');
      var after = { name: canonical, smiles: canonical, role: 'product' };
      var event = buildEvent(reviewState, {
        target: eventTarget(reviewState, experiment, 'productSmiles'),action: 'edit',before: before,after: after,
        reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,
        note: 'canonical structure accepted' + (opts.formula ? ' (formula ' + opts.formula + ')' : '')
          + '; the species name holds the canonical SMILES because the source reports no compound name',
      });
      var edits = Object.assign({}, reviewState.fieldEdits[experiment.experimentId] || {}, {
        productSmiles: { smiles: canonical, formula: opts.formula || null, stereo: opts.stereo || null },
      });
      var allEdits = Object.assign({}, reviewState.fieldEdits);
      allEdits[experiment.experimentId] = edits;
      var priorEdits = reviewState.fieldEdits[experiment.experimentId];
      var next = withPending(Object.assign({}, reviewState, { fieldEdits: allEdits }), event, {
        experimentId: experiment.experimentId,field: 'productSmiles',undo: { fieldEdits: priorEdits === undefined ? null : priorEdits },
      });
      return { state: appendEvent(next, event, revision), event: event };
    };
    reducers.reopen = function (reviewState, options) {
      var opts = options || {};
      var target = opts.target || null;
      if (!target || !target.id) return { state: reviewState, event: null };
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: target,action: 'reopen',reviewRevision: revision,now: opts.now,
        elapsedMs: opts.elapsedMs,actorId: opts.actorId,note: opts.note,
      });
      var next = withPending(appendEvent(reviewState, event, revision), event, {
        experimentId: target.kind === 'experiment' ? target.id : null,field: target.field || null,
      });
      return { state: next, event: event };
    };
    reducers.addExperiment = function (reviewState, options) {
      var opts = options || {};
      var label = String(opts.entryLabel === undefined || opts.entryLabel === null ? '' : opts.entryLabel).trim();
      var sequence = reviewState.experiments.length + 1;
      var experimentId = 'exp_added_' + sequence;
      var experiment = {
        experimentId: experimentId,paperId: reviewState.paperId,entryLabel: label || 'new-' + sequence,section: 'added by reviewer',
        conditions: {},status: 'needs_review',evidenceRefs: [],flags: [],
        revision: 1,notes: opts.note || 'Added from the review workbench as a missed experiment. Conditions and evidence are not recorded yet.',
      };
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: { kind: 'experiment', id: experimentId },action: 'add',after: { kind: 'experiment', value: experiment },reviewRevision: revision,
        now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,note: opts.note || 'missed experiment added',
      });
      var next = Object.assign({}, reviewState, {
        experiments: reviewState.experiments.concat([experiment]),focus: { index: reviewState.experiments.length, field: 'yield' },
      });
      next = withPending(next, event, {
        experimentId: experimentId,field: 'entryLabel',optimisticExperiment: experiment,priorFocus: reviewState.focus,
        undo: { experimentId: experimentId },
      });
      return { state: appendEvent(next, event, revision), event: event };
    };
    reducers.addOutcome = function (reviewState, options) {
      var opts = options || {};
      var experiment = reviewState.experiments[reviewState.focus.index];
      if (!experiment) return { state: reviewState, event: null };
      var raw = opts.raw === undefined || opts.raw === null ? '' : String(opts.raw);
      var outcomeId = 'out_added_' + (reviewState.outcomes.length + 1);
      var outcome = {
        outcomeId: outcomeId,experimentId: experiment.experimentId,role: 'competing',yield: {
          raw: raw,measure: format.parseYieldRaw(raw).measure,basis: 'not_reported',scope: 'not_reported',
        },status: 'needs_review',evidenceRefs: (experiment.evidenceRefs || []).slice(),
      };
      if (opts.productName) {
        outcome.product = { name: String(opts.productName), role: 'product' };
      }
      var revision = reviewState.reviewRevision;
      var event = buildEvent(reviewState, {
        target: { kind: 'experiment', id: experiment.experimentId, field: 'competing_outcome' },action: 'add',after: { kind: 'outcome', value: outcome },
        reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,actorId: opts.actorId,
        errorCategory: 'competing_pathway',note: opts.note || 'competing outcome added',
      });
      var competing = Object.assign({}, reviewState.index.competingByExp);
      competing[experiment.experimentId] = (competing[experiment.experimentId] || []).concat([outcome]);
      var next = Object.assign({}, reviewState, {
        outcomes: reviewState.outcomes.concat([outcome]),index: Object.assign({}, reviewState.index, { competingByExp: competing }),
      });
      next = withPending(next, event, {
        experimentId: experiment.experimentId,field: 'competing_outcome',optimisticOutcome: outcome,undo: { outcomeId: outcomeId },
      });
      return { state: appendEvent(next, event, revision), event: event };
    };
    reducers.bumpTemplate = function (reviewState, options) {
      var opts = options || {};
      var templateId = opts.templateId;
      var template = reviewState.index.templatesById[templateId];
      if (!template) return { state: reviewState, event: null };
      var dependents = reviewState.experiments.filter(function (experiment) {
        return experiment.templateRef === templateId;
      });
      var revision = reviewState.reviewRevision;
      var nextRevision = (template.revision || 1) + 1;
      var nextTemplate = Object.assign({}, template, { revision: nextRevision });
      if (opts.reactionSmiles !== undefined && opts.reactionSmiles !== null) {
        nextTemplate.reactionSmiles = String(opts.reactionSmiles);
      }
      var templates = reviewState.templates.map(function (entry) {
        return entry.templateId === templateId ? nextTemplate : entry;
      });
      var templatesById = Object.assign({}, reviewState.index.templatesById);
      templatesById[templateId] = nextTemplate;
      var event = buildEvent(reviewState, {
        target: { kind: 'template', id: templateId },action: 'edit',before: { revision: template.revision || 1, reactionSmiles: template.reactionSmiles || null },
        after: { revision: nextRevision, reactionSmiles: nextTemplate.reactionSmiles || '' },reviewRevision: revision,now: opts.now,elapsedMs: opts.elapsedMs,
        actorId: opts.actorId,note: dependents.length + ' dependent entries re-enter review after the template revision bump',
      });
      var next = Object.assign({}, reviewState, {
        templates: templates,index: Object.assign({}, reviewState.index, { templatesById: templatesById }),
      });
      next = withPending(next, event, {
        experimentId: null,field: 'reactionSmiles',optimisticTemplates: templates,priorFocus: reviewState.focus,
        undo: { templates: reviewState.templates },
      });
      return { state: appendEvent(next, event, revision), event: event, dependents: dependents.length };
    };
    /**
     * A Host ack is the only place a review status may advance: adopt the
     * returned package/revision, then drop this event's pending marker.
     */
    reducers.acceptAck = function (reviewState, ack, eventId) {
      if (!ack || typeof ack !== 'object') return reviewState;
      var revision = Number.isInteger(ack.revision) && ack.revision > 0 ? ack.revision : reviewState.reviewRevision;
      var events = reviewState.events;
      if (eventId) {
        events = events.map(function (event) {
          return event.eventId === eventId ? Object.assign({}, event, { reviewRevision: revision }) : event;
        });
      }
      var pending = withoutPending(reviewState, eventId);
      var focused = reviewState.experiments[reviewState.focus.index] || null;
      var focusedId = focused ? focused.experimentId : null;
      var field = reviewState.focus.field;
      var next = Object.assign({}, reviewState, { revision: revision, reviewRevision: revision, events: events, pending: pending });
      if (ack.package && typeof ack.package === 'object') {
        try {
          var serverState = state.createReviewState(ack.package, { now: reviewState.startedAt });
          serverState.events = events;
          serverState.startedAt = reviewState.startedAt;
          serverState.fieldEdits = reviewState.fieldEdits;
          serverState.pending = pending;
          serverState.statuses = deriveStatusOverrides(serverState, events);
          serverState.revision = revision;
          serverState.reviewRevision = revision;
          // Re-apply optimistic mutations of still-pending events so an earlier
          // ack's package adoption does not drop a queued add/edit.
          Object.keys(pending).forEach(function (id) {
            var item = pending[id];
            if (item.optimisticExperiment) {
              var known = serverState.experiments.some(function (experiment) {
                return experiment.experimentId === item.optimisticExperiment.experimentId;
              });
              if (!known) serverState.experiments = serverState.experiments.concat([item.optimisticExperiment]);
            }
            if (item.optimisticTemplates) serverState.templates = item.optimisticTemplates;
          });
          var focusIndex = focusedId
            ? serverState.experiments.findIndex(function (experiment) { return experiment.experimentId === focusedId; })
            : -1;
          if (focusIndex < 0) focusIndex = Math.min(reviewState.focus.index, Math.max(0, serverState.experiments.length - 1));
          serverState.focus = { index: focusIndex, field: field };
          next = serverState;
        } catch (error) {
          // A server package that cannot be normalised must not break the review session.
        }
      }
      return next;
    };
    /**
     * Revert every optimistic change belonging to one failed event, and put
     * focus back where the reviewer was so the next keystroke keeps its target.
     */
    reducers.rollbackPending = function (reviewState, eventId) {
      var pending = reviewState.pending && reviewState.pending[eventId];
      if (!pending) return reviewState;
      var next = Object.assign({}, reviewState, { pending: withoutPending(reviewState, eventId) });
      var undo = pending.undo || {};
      if (undo.fieldEdits !== undefined) {
        var allEdits = Object.assign({}, reviewState.fieldEdits);
        if (undo.fieldEdits === null) delete allEdits[pending.experimentId];
        else allEdits[pending.experimentId] = undo.fieldEdits;
        next.fieldEdits = allEdits;
      }
      if (undo.experimentId) {
        next.experiments = reviewState.experiments.filter(function (experiment) {
          return experiment.experimentId !== undo.experimentId;
        });
      }
      if (undo.outcomeId) {
        next.outcomes = reviewState.outcomes.filter(function (outcome) {
          return outcome.outcomeId !== undo.outcomeId;
        });
        var competing = Object.assign({}, reviewState.index.competingByExp);
        Object.keys(competing).forEach(function (experimentId) {
          competing[experimentId] = competing[experimentId].filter(function (outcome) {
            return outcome.outcomeId !== undo.outcomeId;
          });
        });
        next.index = Object.assign({}, reviewState.index, { competingByExp: competing });
      }
      if (undo.templates) {
        var templatesById = {};
        undo.templates.forEach(function (template) { templatesById[template.templateId] = template; });
        next.templates = undo.templates;
        next.index = Object.assign({}, reviewState.index, { templatesById: templatesById });
      }
      if (pending.priorFocus) {
        var lastIndex = Math.max(0, next.experiments.length - 1);
        next.focus = {
          index: Math.max(0, Math.min(lastIndex, pending.priorFocus.index)),field: pending.priorFocus.field,
        };
      }
      return next;
    };
    /* =========================================================================
     * SECTION 7 — keyboard map (pure resolution + text-input suppression)
     * ========================================================================= */
    var keymap = {};
    keymap.isTextInputTarget = function (target) {
      if (!target || typeof target !== 'object') return false;
      var tag = String(target.tagName || '').toUpperCase();
      if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
      if (tag === 'INPUT') {
        var type = String(target.type || 'text').toLowerCase();
        return ['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'range', 'color'].indexOf(type) === -1;
      }
      return target.isContentEditable === true;
    };
    var KEY_ACTIONS = {
      a: 'confirm',e: 'edit',r: 'reject',d: 'defer',
      n: 'next',s: 'add','?': 'help',Escape: 'escape',
      j: 'next-entry',k: 'prev-entry',ArrowDown: 'next-entry',ArrowUp: 'prev-entry',
    };
    /**
     * Resolve one keydown into a workbench action.
     * Text inputs swallow every shortcut except Escape; overlays own their keys.
     * @returns {{type:string, index?:number}|null}
     */
    keymap.resolveKey = function (input) {
      var key = input && typeof input.key === 'string' ? input.key : '';
      if (input && input.overlay) {
        if (key === 'Escape') return { type: 'escape' };
        if (keymap.isTextInputTarget(input.target)) return null;
        if (input.overlay === 'reject' && /^[0-9]$/.test(key)) {
          return { type: 'reject-category', index: key === '0' ? 9 : Number(key) - 1 };
        }
        if (input.overlay === 'help') return key === '?' ? { type: 'escape' } : null;
        return null;
      }
      if (keymap.isTextInputTarget(input && input.target)) {
        return key === 'Escape' ? { type: 'escape' } : null;
      }
      if (input && (input.ctrlKey || input.metaKey || input.altKey)) return null;
      var action = KEY_ACTIONS[key];
      if (!action && key.length === 1) action = KEY_ACTIONS[key.toLowerCase()];
      return action ? { type: action } : null;
    };
    /* =========================================================================
     * SECTION 8 — Host RPC wrapper + embedded demo fixture (mock)
     * ========================================================================= */
    var RPC_ENDPOINTS = {
      list: 'reviews/list',get: 'review/get',apply: 'review/apply',reopen: 'review/reopen',
      stats: 'review/stats',renderTemplate: 'render/template',validateChem: 'chem/validate',exportRun: 'export',
      pageText: 'document/text',
    };
    function unwrapRpcResult(result) {
      if (result && typeof result === 'object' && result.ok === true) return result.value;
      if (result && typeof result === 'object' && result.ok === false) {
        var message = result.error && result.error.message ? result.error.message : 'RPC call failed';
        var error = new Error(message);
        error.code = result.error && result.error.code;
        error.details = result.error && result.error.details;
        throw error;
      }
      return result;
    }
    function normalizePaperRow(row) {
      if (!row || typeof row !== 'object') return null;
      var paperId = row.paperId || row.id || row.paper_id;
      if (!paperId) return null;
      return {
        paperId: String(paperId),title: row.title || (row.meta && row.meta.title) || null,doi: row.doi || (row.meta && row.meta.doi) || null,
        journal: row.journal || (row.meta && row.meta.journal) || null,year: row.year || (row.meta && row.meta.year) || null,
        experimentCount: typeof row.experimentCount === 'number' ? row.experimentCount : (typeof row.total === 'number' ? row.total : null),
        confirmedCount: typeof row.confirmedCount === 'number' ? row.confirmedCount : (typeof row.verified === 'number' ? row.verified : (typeof row.confirmed === 'number' ? row.confirmed : null)),
        rejectedCount: typeof row.rejected === 'number' ? row.rejected : null,pendingCount: typeof row.pending === 'number' ? row.pending : null,
        latestRevision: typeof row.latestRevision === 'number' ? row.latestRevision : null,sourceAvailable: row.sourceAvailable !== false,
        sourceLabel: row.sourceLabel || null,
      };
    }
    function normalizePaperList(value) {
      var raw = value;
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        raw = value.papers || value.rows || value.items || value.packages || [];
      }
      if (!Array.isArray(raw)) return [];
      return raw.map(normalizePaperRow).filter(Boolean);
    }
    function normalizeChemResult(value) {
      if (!value || typeof value !== 'object') return { valid: false, error: 'Host returned no validation result' };
      var canonical = value.canonicalSmiles || value.canonical_smiles || value.smiles || '';
      var formula = value.formula || value.molecularFormula || value.molecular_formula || '';
      var rawStereo = value.stereo || value.stereoSummary || value.stereo_summary || '';
      var stereo = '';
      if (typeof rawStereo === 'string') stereo = rawStereo;
      else if (rawStereo && typeof rawStereo === 'object') {
        if (rawStereo.present === true) stereo = 'stereo defined' + (rawStereo.canonicalSmiles ? ' · ' + rawStereo.canonicalSmiles : '');
        else if (rawStereo.present === false) stereo = 'no stereo defined';
      }
      var valid = value.valid === false ? false : (value.valid === true || Boolean(canonical));
      return {
        valid: valid,canonicalSmiles: canonical,formula: formula,stereo: stereo,
        error: value.error ? String(value.error) : (valid ? '' : 'structure rejected by the chemistry validator'),
      };
    }
    function createRpcHost(connection) {
      var rpc = connection && connection.rpc;
      if (!rpc || typeof rpc.call !== 'function') return null;
      function call(endpoint, payload, signal) {
        return rpc.call(RPC_CHANNEL, endpoint, payload === undefined ? {} : payload, signal)
          .then(unwrapRpcResult);
      }
      return {
        mode: 'host',available: true,call: call,listPapers: function (signal) {
          return call(RPC_ENDPOINTS.list, {}, signal).then(normalizePaperList);
        },getPackage: function (paperId, signal) {
          return call(RPC_ENDPOINTS.get, { paperId: paperId }, signal).then(normalizePackage);
        },applyEvent: function (event, signal) {
          return call(RPC_ENDPOINTS.apply, event, signal);
        },reopen: function (payload, signal) {
          return call(RPC_ENDPOINTS.reopen, payload, signal);
        },renderTemplate: function (reactionSmiles, signal) {
          return call(RPC_ENDPOINTS.renderTemplate, { reactionSmiles: reactionSmiles, width: 560 }, signal)
            .then(normalizeRenderResult);
        },validateChem: function (input, signal) {
          var text = input === null || input === undefined ? '' : String(input);
          var isMolfile = /M\s+END/.test(text) || /V[23]000/.test(text);
          var payload = isMolfile ? { molblock: text } : { smiles: text };
          return call(RPC_ENDPOINTS.validateChem, payload, signal).then(normalizeChemResult);
        },exportRun: function (payload, signal) {
          return call(RPC_ENDPOINTS.exportRun, payload, signal);
        },pageText: function (sourcePath, page, paperId, signal) {
          return call(RPC_ENDPOINTS.pageText, {
            path: sourcePath || null,paperId: paperId || null,page: page,
          }, signal);
        },
      };
    }
    /**
     * Classify a failed review write: a Host rejection (an error envelope with
     * a code) is terminal for auto-retry but stays queued for manual retry; a
     * transport failure (no code) is retried automatically.
     */
    function classifyWriteFailure(error) {
      var code = error && error.code ? String(error.code) : null;
      return {
        code: code || 'transport_error',serverRejected: Boolean(code),autoRetry: !code,retryable: true,
      };
    }
    function normalizeRenderResult(value) {      if (typeof value === 'string' && value.indexOf('<svg') !== -1) return { svg: value };
      if (!value || typeof value !== 'object') throw new Error('Renderer returned no SVG payload');
      if (typeof value.svg === 'string') return { svg: value.svg };
      if (typeof value.svgText === 'string') return { svg: value.svgText };
      if (typeof value.dataUrl === 'string') return { dataUrl: value.dataUrl };
      if (typeof value.path === 'string') {
        throw new Error('Renderer returned a filesystem path (' + value.path + '); the browser half needs SVG text or a data URL');
      }
      throw new Error('Renderer response has no svg/svgText/dataUrl field');
    }
    /* -- embedded demo fixture: the public six-entry p05 ReviewPackage -- */
    /* Identical to benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json: the
     * anonymised public demo (DOIs withheld, no local paths, 6 of the 14 curated entries).
     * Every anchor is a seed-row (workbook sheet/row/entry) anchor; no page evidence is invented. */
    var MOCK_PACKAGE = {
      "schemaVersion": "0.1.0",
      "paperId": "p05",
      "runId": "B02-p05-r1",
      "revision": 1,
      "meta": {
        "sourceFiles": [
          {
            "path": "data/[3+2]dataset-20261130.xlsx",
            "kind": "table",
            "sha256": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
          }
        ],
        "notes": "Public six-entry demo subset of a larger curated corpus. The full corpus stays local and is intentionally not published; source PDFs/SI are not attached, so evidence anchors are seed-row (workbook sheet/row) anchors, never page-level quotes."
      },
      "templates": [
        {
          "templateId": "tpl_nitrone_3plus2",
          "label": "Nitrone [3+2] cycloaddition - shared scaffold (p05 condition screen)",
          "revision": 1,
          "notes": "Shared scaffold across entries 10-23; per-entry substrate/product SMILES are in gold-seed.json."
        }
      ],
      "experiments": [
        {
          "experimentId": "exp_10",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "10",
          "section": "source workbook Sheet1 row 13",
          "conditions": {
            "temperature": {
              "raw": "145",
              "value": 145,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "10 h",
              "value": 10.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.0025M",
              "value": 0.0025,
              "operator": "=",
              "unit": "mol/L"
            }
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row13"
          ],
          "flags": [
            "flag_yield_nr"
          ],
          "revision": 1,
          "notes": "Source Sheet1 row 13 verbatim in gold-seed.json; evidence ev_row13 anchors that row."
        },
        {
          "experimentId": "exp_11",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "11",
          "section": "source workbook Sheet1 row 14",
          "conditions": {
            "temperature": {
              "raw": "150",
              "value": 150,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "10 h",
              "value": 10.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.0025M",
              "value": 0.0025,
              "operator": "=",
              "unit": "mol/L"
            }
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row14"
          ],
          "flags": [],
          "revision": 1,
          "notes": "Source Sheet1 row 14 verbatim in gold-seed.json; evidence ev_row14 anchors that row."
        },
        {
          "experimentId": "exp_12",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "12",
          "section": "source workbook Sheet1 row 15",
          "conditions": {
            "temperature": {
              "raw": "150",
              "value": 150,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "10 h",
              "value": 10.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.01M",
              "value": 0.01,
              "operator": "=",
              "unit": "mol/L"
            }
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row15"
          ],
          "flags": [],
          "revision": 1,
          "notes": "Source Sheet1 row 15 verbatim in gold-seed.json; evidence ev_row15 anchors that row."
        },
        {
          "experimentId": "exp_13",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "13",
          "section": "source workbook Sheet1 row 16",
          "conditions": {
            "temperature": {
              "raw": "160",
              "value": 160,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "8 h",
              "value": 8.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.0025M",
              "value": 0.0025,
              "operator": "=",
              "unit": "mol/L"
            }
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row16"
          ],
          "flags": [],
          "revision": 1,
          "notes": "Source Sheet1 row 16 verbatim in gold-seed.json; evidence ev_row16 anchors that row."
        },
        {
          "experimentId": "exp_14",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "14",
          "section": "source workbook Sheet1 row 17",
          "conditions": {
            "temperature": {
              "raw": "150",
              "value": 150,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "10 h",
              "value": 10.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.0025M",
              "value": 0.0025,
              "operator": "=",
              "unit": "mol/L"
            },
            "other": {
              "reagentsRaw": "4 Å molecular sieves"
            }
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row17"
          ],
          "flags": [
            "flag_reagents_unparsed"
          ],
          "revision": 1,
          "notes": "Source Sheet1 row 17 verbatim in gold-seed.json; evidence ev_row17 anchors that row."
        },
        {
          "experimentId": "exp_15",
          "paperId": "p05",
          "templateRef": "tpl_nitrone_3plus2",
          "entryLabel": "15",
          "section": "source workbook Sheet1 row 18",
          "conditions": {
            "temperature": {
              "raw": "150",
              "value": 150,
              "operator": "=",
              "unit": "°C"
            },
            "time": {
              "raw": "10 h",
              "value": 10.0,
              "operator": "=",
              "unit": "h"
            },
            "solvent": [
              {
                "name": "1,2-Dichlorobenzene"
              }
            ],
            "concentration": {
              "raw": "0.0025M",
              "value": 0.0025,
              "operator": "=",
              "unit": "mol/L"
            },
            "equivalents": [
              {
                "species": "MgSO4",
                "amount": {
                  "raw": "MgSO4 2.0 eq.",
                  "value": 2.0,
                  "operator": "=",
                  "unit": "equiv"
                }
              }
            ]
          },
          "status": "imported",
          "evidenceRefs": [
            "ev_row18"
          ],
          "flags": [],
          "revision": 1,
          "notes": "Source Sheet1 row 18 verbatim in gold-seed.json; evidence ev_row18 anchors that row."
        }
      ],
      "outcomes": [
        {
          "outcomeId": "out_10",
          "experimentId": "exp_10",
          "role": "desired",
          "yield": {
            "raw": "n.r.",
            "measure": {
              "raw": "n.r.",
              "operator": "not_reported"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row13"
          ]
        },
        {
          "outcomeId": "out_11",
          "experimentId": "exp_11",
          "role": "desired",
          "yield": {
            "raw": "35%",
            "measure": {
              "raw": "35%",
              "value": 35,
              "operator": "=",
              "unit": "%"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row14"
          ]
        },
        {
          "outcomeId": "out_12",
          "experimentId": "exp_12",
          "role": "desired",
          "yield": {
            "raw": "29%",
            "measure": {
              "raw": "29%",
              "value": 29,
              "operator": "=",
              "unit": "%"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row15"
          ]
        },
        {
          "outcomeId": "out_13",
          "experimentId": "exp_13",
          "role": "desired",
          "yield": {
            "raw": "32%",
            "measure": {
              "raw": "32%",
              "value": 32,
              "operator": "=",
              "unit": "%"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row16"
          ]
        },
        {
          "outcomeId": "out_14",
          "experimentId": "exp_14",
          "role": "desired",
          "yield": {
            "raw": "34%",
            "measure": {
              "raw": "34%",
              "value": 34,
              "operator": "=",
              "unit": "%"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row17"
          ]
        },
        {
          "outcomeId": "out_15",
          "experimentId": "exp_15",
          "role": "desired",
          "yield": {
            "raw": "35%",
            "measure": {
              "raw": "35%",
              "value": 35,
              "operator": "=",
              "unit": "%"
            },
            "basis": "not_reported",
            "scope": "not_reported"
          },
          "status": "machine",
          "evidenceRefs": [
            "ev_row18"
          ]
        }
      ],
      "evidence": [
        {
          "evidenceId": "ev_row13",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 13,
            "entry": "10"
          },
          "text": "A13=\"[doi withheld]\" | B13=10 | C13=\"C=C[C@@]1(C(C[C@@H]2C3)=O)[C@@]2(CCC[N+]([O-])=C)C4(OCCO4)CC3C1\" | D13=\"[H][C@@]12CC[N@](O2)CCCC3(C4(OCCO4)C5)[C@@]16CC5C[C@H]3CC6=O\" | E13=145 | F13=\"1,2-Dichlorobenzene\" | G13=\"0.0025M\" | I13=\"10 h\" | J13=\"n.r.\"",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        },
        {
          "evidenceId": "ev_row14",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 14,
            "entry": "11"
          },
          "text": "B14=11 | E14=150 | F14=\"1,2-Dichlorobenzene\" | G14=\"0.0025M\" | I14=\"10 h\" | J14=0.35",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        },
        {
          "evidenceId": "ev_row15",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 15,
            "entry": "12"
          },
          "text": "B15=12 | E15=150 | F15=\"1,2-Dichlorobenzene\" | G15=\"0.01M\" | I15=\"10 h\" | J15=0.29",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        },
        {
          "evidenceId": "ev_row16",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 16,
            "entry": "13"
          },
          "text": "B16=13 | E16=160 | F16=\"1,2-Dichlorobenzene\" | G16=\"0.0025M\" | I16=\"8 h\" | J16=0.32",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        },
        {
          "evidenceId": "ev_row17",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 17,
            "entry": "14"
          },
          "text": "B17=14 | E17=150 | F17=\"1,2-Dichlorobenzene\" | G17=\"0.0025M\" | H17=\"4 Å molecular sieves\" | I17=\"10 h\" | J17=0.34",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        },
        {
          "evidenceId": "ev_row18",
          "kind": "table",
          "anchor": {
            "sourcePath": "data/[3+2]dataset-20261130.xlsx",
            "sheet": "Sheet1",
            "row": 18,
            "entry": "15"
          },
          "text": "B18=15 | E18=150 | F18=\"1,2-Dichlorobenzene\" | G18=\"0.0025M\" | H18=\"MgSO4 2.0 eq.\" | I18=\"10 h\" | J18=0.35",
          "checksum": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
        }
      ],
      "flags": [
        {
          "flagId": "flag_seed_row_anchor",
          "code": "SEED_ROW_ANCHOR",
          "severity": "warning",
          "message": "All 14 evidence entries are seed-row anchors (sourcePath + sheet + row + entry) into the user's XLSX, not page-level evidence. They are provenance evidence only: no PDF/SI exists locally, so no page or quote can be cited. Replace with page anchors after the paper PDF is attached.",
          "target": {
            "kind": "package"
          }
        },
        {
          "flagId": "flag_missing_evidence_page",
          "code": "MISSING_EVIDENCE",
          "severity": "warning",
          "message": "Fields the source row genuinely does not record: page-level anchor/quote (no PDF), dr (the dr column is filled only for entries 25-28, not 10-23), yield basis (isolated/NMR is not stated), and the SI. These are recorded as absent/not_reported, never guessed.",
          "target": {
            "kind": "package"
          }
        },
        {
          "flagId": "flag_missing_yield_basis",
          "code": "MISSING_YIELD_BASIS",
          "severity": "warning",
          "message": "The 产率 column does not state an isolated/NMR/crude/LC-MS basis; outcome.yield.basis is not_reported for every outcome, and scope is not_reported (no step-count text for these entries)."
        },
        {
          "flagId": "flag_yield_nr",
          "code": "OUTCOME_NOT_REPORTED",
          "severity": "warning",
          "message": "Entry 10 records 'n.r.' in 产率: no yield value is invented.",
          "target": {
            "kind": "outcome",
            "id": "out_10"
          }
        },
        {
          "flagId": "flag_microwave",
          "code": "CONDITION_HEATING_MODE",
          "severity": "info",
          "message": "Entries 20-23 record '150 (microwave)': parsed as 150 °C plus conditions.other.heatingMode='microwave'. Entries 10-19 record no heating mode."
        },
        {
          "flagId": "flag_reagents_unparsed",
          "code": "REAGENTS_UNPARSED",
          "severity": "warning",
          "message": "Entries 14 ('4 Å molecular sieves') and 19/23 ('BHT/DIPEA 2.0 eq.') do not fit an unambiguous per-species equivalent pattern, so equivalents is omitted and the cell is kept verbatim in conditions.other.reagentsRaw. No amount or role is guessed."
        },
        {
          "flagId": "flag_roles_unassigned",
          "code": "CATALYST_ADDITIVE_ROLE_UNASSIGNED",
          "severity": "info",
          "message": "conditions.equivalents lists species/amount exactly as written; catalyst vs additive vs base roles are NOT assigned because the column is labelled '试剂/当量'."
        }
      ],
      "provenance": {
        "modelId": "human-seed-import",
        "skillVersion": "0.1.0",
        "toolVersions": [],
        "generatedToolRefs": [],
        "createdAt": "2026-11-30T00:00:00Z"
      },
      "coverage": [
        {
          "sourceId": "src_workbook",
          "kind": "table",
          "pages": {
            "from": 1,
            "to": 1
          },
          "status": "partial",
          "note": "6 of 14 curated entries are published in this demo subset"
        }
      ]
    };
    var mock = {};
    mock.buildMockPackage = function () { return cloneJson(MOCK_PACKAGE); };
    mock.papers = function () {
      return [{
        paperId: 'p05', title: null, doi: null, journal: null, year: null, experimentCount: 6, confirmedCount: 0, sourceAvailable: false,
        sourceLabel: 'Public demo subset: 6 of 14 curated entries (Sheet1 rows 13-18)',
      }];
    };
    function createMockHost(pkg) {
      var revision = pkg.revision || 1;
      return {
        mode: 'mock',available: false,call: function () { return Promise.reject(new Error('mock host: no RPC channel')); },
        listPapers: function () { return Promise.resolve(mock.papers()); },getPackage: function (paperId) {
          if (paperId && paperId !== pkg.paperId) {
            return Promise.reject(new Error('paper ' + paperId + ' is not part of the bundled demo package'));
          }
          return Promise.resolve(cloneJson(pkg));
        },applyEvent: function (event) {
          if (event.action !== 'next' && event.action !== 'note') revision += 1;
          return Promise.resolve({ accepted: true, revision: revision, eventId: event.eventId, stored: false, mode: 'mock' });
        },reopen: function () { return Promise.resolve({ revision: revision }); },renderTemplate: function () {
          var error = new Error('RDKit renderer unavailable — host not connected');
          error.code = 'HOST_UNAVAILABLE';
          return Promise.reject(error);
        },validateChem: function () {
          var error = new Error('Chemistry validation unavailable — host not connected');
          error.code = 'HOST_UNAVAILABLE';
          return Promise.reject(error);
        },exportRun: function (payload) {
          return Promise.resolve({
            filename: 'chemdata-' + (payload.paperId || 'paper') + '-review.json',mimeType: 'application/json',content: JSON.stringify(payload, null, 2),mode: 'mock',
          });
        },pageText: function () {
          return Promise.reject(new Error('document service unavailable — host not connected'));
        },
      };
    }
    /* =========================================================================
     * SECTION 9 — view model (pure; shared by the React component and preview)
     * ========================================================================= */
    function tableLabel(pkg) {
      if (!pkg) return '';
      var pages = [];
      var sheets = [];
      var rows = [];
      (pkg.evidence || []).forEach(function (record) {
        var anchor = record && record.anchor ? record.anchor : {};
        if (Number.isInteger(anchor.page)) pages.push(anchor.page);
        if (anchor.sheet && sheets.indexOf(anchor.sheet) === -1) sheets.push(anchor.sheet);
        if (Number.isInteger(anchor.row)) rows.push(anchor.row);
      });
      if (pages.length) return 'page ' + Math.min.apply(null, pages) + (pages.length > 1 ? '–' + Math.max.apply(null, pages) : '');
      if (sheets.length) {
        var label = sheets.join(' / ');
        if (rows.length) {
          var min = Math.min.apply(null, rows);
          var max = Math.max.apply(null, rows);
          label += ' · rows ' + min + (max !== min ? '–' + max : '');
        }
        return label;
      }
      var labels = (pkg.experiments || []).map(function (experiment) { return experiment.entryLabel; });
      return labels.length ? 'entries ' + labels[0] + '–' + labels[labels.length - 1] : '';
    }
    function isSourceMissing(pkg, paper) {
      if (paper && paper.sourceAvailable === false) return true;
      if (!pkg) return false;
      var coverage = Array.isArray(pkg.coverage) ? pkg.coverage : [];
      return coverage.some(function (entry) {
        return entry && (entry.kind === 'main_text' || entry.kind === 'si') && entry.status === 'skipped';
      });
    }
    function buildBreadcrumb(pkg, paper) {
      if (!pkg) return { project: 'ChemData · Review', paper: '', table: '' };
      var doi = (paper && paper.doi) || (pkg.meta && pkg.meta.doi) || null;
      var title = (paper && paper.title) || (pkg.meta && pkg.meta.title) || null;
      var paperText = pkg.paperId + (title ? ' · ' + title : doi ? ' · ' + doi : '');
      return { project: 'ChemData · Review', paper: paperText, table: tableLabel(pkg) };
    }
    function buildMachineBadge(pkg) {
      if (!pkg) return '';
      var provenance = pkg.provenance || {};
      var parts = ['machine'];
      if (provenance.skillVersion) parts.push('skill ' + provenance.skillVersion);
      if (pkg.runId) parts.push('run ' + pkg.runId);
      if (provenance.modelId) parts.push(provenance.modelId);
      return parts.join(' · ');
    }
    function createViewModel(input) {
      var reviewState = input.state || null;
      var pkg = input.pkg || null;
      var now = input.now || Date.now();
      var stats = reviewState ? vrph.computeStats(reviewState, now) : null;
      var focused = reviewState && reviewState.focus.index >= 0 ? reviewState.experiments[reviewState.focus.index] || null : null;
      var outcome = focused ? state.primaryOutcome(reviewState, focused) : null;
      var template = focused && focused.templateRef ? reviewState.index.templatesById[focused.templateRef] || null : null;
      var focusedField = reviewState ? reviewState.focus.field : 'yield';
      var evidenceSelection = reviewState && focused
        ? evidence.selectEvidence(reviewState, evidence.refsForField(focused, outcome, focusedField))
        : evidence.selectEvidence(null, []);
      if (evidenceSelection.mode === 'page' && !evidenceSelection.text) {
        var pageKey = (reviewState ? reviewState.paperId : '') + ':' + evidenceSelection.page;
        var pageEntry = (input.pageTextCache || {})[pageKey];
        if (pageEntry && pageEntry.text) evidenceSelection.text = pageEntry.text;
        evidenceSelection.pageTextState = pageEntry ? pageEntry.state : 'idle';
        evidenceSelection.pageTextError = pageEntry ? pageEntry.error : null;
        evidenceSelection.pageTextCode = pageEntry ? pageEntry.code : null;
      }
      var paper = null;
      var papers = Array.isArray(input.papers) ? input.papers : [];
      for (var i = 0; i < papers.length; i += 1) {
        if (reviewState && papers[i].paperId === reviewState.paperId) { paper = papers[i]; break; }
      }
      var rows = reviewState ? state.tableRows(reviewState) : [];
      var shared = reviewState ? state.sharedConditions(reviewState) : [];
      var flagsForFocus = focused
        ? (focused.flags || []).map(function (flagId) {
          return reviewState.index.flagsById[flagId] || { flagId: flagId, severity: 'warning', message: flagId };
        })
        : [];
      var renderEntry = { status: 'idle' };
      if (template && template.reactionSmiles) {
        var cache = input.renderCache || {};
        renderEntry = cache[template.reactionSmiles] || { status: 'idle' };
      }
      var pendingByExperiment = {};
      var pendingCount = 0;
      if (reviewState && reviewState.pending) {
        Object.keys(reviewState.pending).forEach(function (eventId) {
          var item = reviewState.pending[eventId];
          pendingCount += 1;
          if (item.experimentId) pendingByExperiment[item.experimentId] = item;
        });
      }
      var focusedPending = focused && pendingByExperiment[focused.experimentId]
        ? pendingByExperiment[focused.experimentId]
        : null;
      return {
        phase: input.phase || 'ready',papers: papers,pkg: pkg,state: reviewState,
        now: now,stats: stats,paper: paper,paperId: reviewState ? reviewState.paperId : pkg ? pkg.paperId : null,
        breadcrumb: buildBreadcrumb(pkg, paper),machineBadge: buildMachineBadge(pkg),mock: Boolean(input.mock),hostError: input.hostError || null,
        notice: input.notice || '',access: input.access || { status: 'idle', pending: 0, error: null },
        focus: reviewState ? reviewState.focus : { index: -1, field: 'yield' },focused: focused,outcome: outcome,template: template,
        focusedField: focusedField,focusedFlags: flagsForFocus,focusedPending: focusedPending,pendingByExperiment: pendingByExperiment,
        pendingCount: pendingCount,evidence: evidenceSelection,productStructure: reviewState && focused ? state.effectiveProductSmiles(reviewState, focused) : null,
        rows: rows,shared: shared,sourceMissing: input.sourceMissing !== undefined ? input.sourceMissing : isSourceMissing(pkg, paper),editor: input.editor || null,
        overlay: input.overlay || null,renderEntry: renderEntry,pythonUnavailable: Boolean(input.pythonUnavailable),
        structure: template && template.reactionSmiles ? template.reactionSmiles : null,
      };
    }
    /* =========================================================================
     * SECTION 10 — render helpers (pure functions returning React elements)
     * ========================================================================= */
    function el(tag, props) {
      var args = [tag, props];
      for (var i = 2; i < arguments.length; i += 1) args.push(arguments[i]);
      return h.apply(null, args);
    }
    function button(label, props, text) {
      return el('button', Object.assign({ type: 'button', className: 'cdw-btn' }, props || {}), text === undefined ? label : text);
    }
    function kbd(label) {
      return el('kbd', { className: 'cdw-kbd' }, label);
    }
    function statusDot(status) {
      var meta = format.statusMeta(status);
      return el('span', { className: 'cdw-dot cdw-dot-' + meta.cls, 'aria-hidden': 'true' });
    }
    function statusChip(status) {
      var meta = format.statusMeta(status);
      return el('span', { className: 'cdw-status' }, statusDot(status), el('span', null, meta.label));
    }
    function renderBanner(model) {
      var children = [];
      if (model.mock) {
        children.push(el('div', { key: 'mock', className: 'cdw-banner cdw-banner-warn', role: 'note' },el('strong', null, 'MOCK DATA — host unavailable. '),
          'Rendering the bundled p05 demo package (source workbook anchors only, no paper pages). Review actions are simulated locally and are not persisted.'));
      }
      if (model.pythonUnavailable) {
        children.push(el('div', { key: 'python', className: 'cdw-banner cdw-banner-info', role: 'note' },
          'Python/RDKit unavailable — structure rendering and chemistry validation are disabled. Structural package data is still shown truthfully.'));
      }
      if (model.sourceMissing && model.phase === 'ready') {
        children.push(el('div', { key: 'source', className: 'cdw-banner cdw-banner-warn', role: 'note' },el('strong', null, 'Source not attached. '),
          'No local paper PDF/SI exists for this paper: page text and quotes cannot be shown. Evidence below is ',el('em', null, 'seed-row provenance only'),'. ',
          button('Attach source PDF', { className: 'cdw-btn cdw-btn-small', onClick: model.actions.openSource }, 'Attach source PDF')));
      }
      return children;
    }
    function renderHeader(model) {
      var stats = model.stats || { total: 0, confirmed: 0, vrph: 0, elapsedMs: 0, perCategory: {}, rejected: 0, deferred: 0 };
      var categoryChips = Object.keys(stats.perCategory).map(function (category) {
        return el('span', { key: category, className: 'cdw-chip cdw-chip-error', title: 'rejections recorded with this error category' },
          category, ' ×', String(stats.perCategory[category]));
      });
      return el('header', { className: 'cdw-header' },el('div', { className: 'cdw-crumbs' },el('span', { className: 'cdw-crumb-project' }, model.breadcrumb.project),
          model.breadcrumb.paper ? el('span', { className: 'cdw-crumb-sep', 'aria-hidden': 'true' }, '›') : null,
          model.breadcrumb.paper ? el('span', { className: 'cdw-crumb-paper' }, model.breadcrumb.paper) : null,
          model.breadcrumb.table ? el('span', { className: 'cdw-crumb-sep', 'aria-hidden': 'true' }, '·') : null,
          model.breadcrumb.table ? el('span', { className: 'cdw-crumb-table' }, model.breadcrumb.table) : null),el('div', { className: 'cdw-header-meta' },
          el('span', { className: 'cdw-machine-badge', title: 'machine extraction baseline (immutable)' }, model.machineBadge || 'machine'),
          el('span', { className: 'cdw-progress', 'aria-label': 'review progress' },el('strong', null, stats.confirmed + '/' + stats.total),' confirmed'),
          model.pendingCount
            ? el('span', { className: 'cdw-chip cdw-chip-saving', title: 'events awaiting a Host ack — not counted until confirmed by the Host' },
              'saving ', String(model.pendingCount))
            : null,el('span', { className: 'cdw-chip cdw-chip-live', title: 'verified rows per hour (live)' },
            el('span', { className: 'cdw-clock-icon', 'aria-hidden': 'true' }, '⏱'),' ', format.formatVrph(stats.vrph), ' · ', format.formatDuration(stats.elapsedMs)),
          categoryChips.length ? el('span', { className: 'cdw-chip-row' }, categoryChips) : null,model.stats && (model.stats.rejected || model.stats.deferred)
            ? el('span', { className: 'cdw-chip-row' },model.stats.rejected ? el('span', { className: 'cdw-chip' }, 'rejected ', String(model.stats.rejected)) : null,
              model.stats.deferred ? el('span', { className: 'cdw-chip' }, 'deferred ', String(model.stats.deferred)) : null)
            : null,el('span', { className: 'cdw-header-actions' },
            button('Provenance', { onClick: model.actions.openProvenance, title: 'model, skill, tool versions and coverage gaps' }),
            button('Export', { onClick: model.actions.doExport, title: 'export the reviewed run' }),
            el('span', { className: 'cdw-save-state', 'aria-live': 'polite' }, accessText(model)))));
    }
    function accessText(model) {
      if (model.mock) return 'demo · not saved';
      var access = model.access || {};
      if (access.status === 'saving') return model.pendingCount ? 'saving ' + model.pendingCount + '…' : 'saving…';
      if (access.status === 'queued') return 'retry queued';
      if (access.status === 'error') return 'save failed';
      if (access.status === 'saved') return 'saved';
      return 'autosave ready';
    }
    function renderPaperList(model) {
      var papers = model.papers || [];
      if (!papers.length) {
        return el('section', { className: 'cdw-card' },el('h2', { className: 'cdw-card-title' }, 'Papers'),
          el('p', { className: 'cdw-muted' }, 'No papers in this project.'));
      }
      return el('section', { className: 'cdw-card', 'aria-label': 'papers' },el('h2', { className: 'cdw-card-title' }, 'Papers'),
        el('ul', { className: 'cdw-paper-list' }, papers.map(function (paper) {
          var active = paper.paperId === model.paperId;
          return el('li', { key: paper.paperId },el('button', {
              type: 'button',className: 'cdw-paper' + (active ? ' cdw-paper-active' : ''),onClick: function () { model.actions.selectPaper(paper.paperId); },
              'aria-current': active ? 'true' : undefined,title: 'open ' + paper.paperId,
            },el('span', { className: 'cdw-paper-id' }, paper.paperId),el('span', { className: 'cdw-paper-sub' }, paper.title || paper.doi || 'title not recorded'),
            el('span', { className: 'cdw-paper-counts' },
              paper.experimentCount !== null && paper.experimentCount !== undefined ? paper.experimentCount + ' rows' : 'rows unknown',
              paper.sourceAvailable === false ? ' · no source' : '')));
        })));
    }
    function renderEntryList(model) {
      var reviewState = model.state;
      var experiments = reviewState ? reviewState.experiments : [];
      return el('section', { className: 'cdw-card cdw-card-grow', 'aria-label': 'entries' },el('h2', { className: 'cdw-card-title' },'Entries ',
          el('span', { className: 'cdw-muted' }, experiments.length ? '· ' + experiments.length : '')),experiments.length
          ? el('ul', { className: 'cdw-entry-list' }, experiments.map(function (experiment, index) {
            var status = state.statusOf(reviewState, experiment);
            var yieldInfo = state.effectiveYield(reviewState, experiment);
            var active = index === model.focus.index;
            var flags = experiment.flags || [];
            var pending = model.pendingByExperiment ? model.pendingByExperiment[experiment.experimentId] : null;
            return el('li', { key: experiment.experimentId },el('button', {
                type: 'button',className: 'cdw-entry' + (active ? ' cdw-entry-active' : '') + (pending ? ' cdw-entry-pending' : ''),
                onClick: function () { model.actions.focusEntry(index, model.focusedField); },'aria-current': active ? 'true' : undefined,
                title: pending ? 'saving ' + pending.action + ' — awaiting the Host ack' : 'entry ' + experiment.entryLabel,
              },pending ? el('span', { className: 'cdw-dot cdw-dot-saving', 'aria-hidden': 'true' }) : statusDot(status),
              el('span', { className: 'cdw-entry-label' }, experiment.entryLabel),el('span', { className: 'cdw-entry-sub' },
                format.conditionText(experiment.conditions, 'temperature'), ' · ',format.conditionText(experiment.conditions, 'time')),
              el('span', { className: 'cdw-entry-yield' }, pending ? 'saving…' : (yieldInfo.raw || '—')),
              flags.length ? el('span', { className: 'cdw-flag-count', title: flags.length + ' package flags' }, '⚑' + flags.length) : null));
          }))
          : el('p', { className: 'cdw-muted' }, 'This package has zero experiments.'));
    }
    function renderEvidenceBody(model) {
      var selection = model.evidence || { mode: 'missing' };
      var fieldLabel = FIELD_LABELS[model.focusedField] || model.focusedField;
      if (!model.focused) {
        return el('p', { className: 'cdw-muted' }, 'No entry focused.');
      }
      if (selection.mode === 'missing') {
        return el('div', { className: 'cdw-evidence-empty' },el('div', { className: 'cdw-warn-title' }, '⚠ No evidence recorded'),
          el('p', null, 'The focused field (', el('strong', null, fieldLabel), ') has no EvidenceAnchor in this package. ',
            'Absence is recorded, never implied: confirm only if the value is verifiable from the attached source, otherwise reject with ',
            el('code', null, 'evidence_misalignment'), ' or defer.'),el('p', { className: 'cdw-muted' }, selection.reason));
      }
      if (selection.mode === 'unusable') {
        return el('div', { className: 'cdw-evidence-empty' },el('div', { className: 'cdw-warn-title' }, '⚠ Anchor without a supported locator'),
          el('p', null, selection.reason),el('pre', { className: 'cdw-pre' }, JSON.stringify(selection.anchor, null, 2)));
      }
      if (selection.mode === 'page') {
        return el('div', { className: 'cdw-evidence-page' },el('div', { className: 'cdw-evidence-meta' },el('span', null, 'Page ', String(selection.page)),
            selection.bbox ? el('span', { className: 'cdw-muted' }, ' bbox [' + selection.bbox.join(', ') + ']') : null,
            el('span', { className: 'cdw-muted' }, ' · ', selection.evidenceId)),selection.quote
            ? el('blockquote', { className: 'cdw-quote' }, el('mark', null, selection.quote))
            : el('p', { className: 'cdw-warn-line' }, '⚠ The anchor names a page but the package records no quote.'),selection.text
            ? el('pre', { className: 'cdw-pre cdw-page-text' }, highlightQuote(selection.text, selection.quote))
            : selection.pageTextState === 'loading'
              ? el('p', { className: 'cdw-muted' }, 'Loading page text through the Host document service…')
              : selection.pageTextState === 'empty'
                ? el('p', { className: 'cdw-warn-line' },'Page ', String(selection.page), ' is empty: the source page has no extractable text. ',
                  'No page text or quote is invented.')
                : el('p', { className: 'cdw-warn-line' },selection.pageTextCode === 'provider_not_configured'
                    ? 'Page text provider not configured'
                    : selection.pageTextCode === 'document_unavailable'
                      ? 'Document service unavailable'
                      : 'Page text unavailable',selection.pageTextError ? ' — ' + selection.pageTextError : '','. No page text or quote is invented.'));
      }
      var summary = evidence.seedRowSummary(selection);
      return el('div', { className: 'cdw-evidence-seed' },el('div', { className: 'cdw-warn-title cdw-seed-title' }, '◇ ', summary),el('p', { className: 'cdw-seed-note' },
          'Seed-row anchor: provenance evidence only. This is not page-level proof and no page, quote or caption exists locally.'),el('dl', { className: 'cdw-kv' },
          selection.sourcePath ? el('div', null, el('dt', null, 'source'), el('dd', { className: 'cdw-path' }, selection.sourcePath)) : null,
          selection.sheet ? el('div', null, el('dt', null, 'sheet'), el('dd', null, selection.sheet)) : null,
          selection.row ? el('div', null, el('dt', null, 'row'), el('dd', null, String(selection.row))) : null,
          selection.entry ? el('div', null, el('dt', null, 'entry'), el('dd', null, selection.entry)) : null,selection.evidence && selection.evidence.checksum
            ? el('div', null, el('dt', null, 'checksum'), el('dd', { className: 'cdw-path' }, selection.evidence.checksum)) : null),selection.text
          ? el('pre', { className: 'cdw-pre cdw-seed-text' }, selection.text)
          : el('p', { className: 'cdw-warn-line' }, '⚠ The package records no verbatim cell text for this anchor.'));
    }
    function highlightQuote(text, quote) {
      if (!quote) return text;
      var index = text.indexOf(quote);
      if (index === -1) return text;
      return [text.slice(0, index), h('mark', { key: 'quote' }, quote), text.slice(index + quote.length)];
    }
    function renderEvidence(model) {
      return el('section', { className: 'cdw-col cdw-col-evidence', 'aria-label': 'source evidence' },el('div', { className: 'cdw-card cdw-card-grow' },
          el('h2', { className: 'cdw-card-title' },'Source evidence ',
            el('span', { className: 'cdw-muted' }, '· focused field: ' + (FIELD_LABELS[model.focusedField] || model.focusedField))),model.focusedFlags.length
            ? el('ul', { className: 'cdw-flag-list' }, model.focusedFlags.map(function (flag) {
              return el('li', { key: flag.flagId, className: 'cdw-flag cdw-flag-' + (flag.severity || 'warning') },
                el('span', { className: 'cdw-flag-code' }, flag.code || flag.flagId),el('span', null, flag.message));
            }))
            : null,renderEvidenceBody(model)));
    }
    function renderStructure(model) {
      var renderEntry = model.renderEntry || { status: 'idle' };
      if (!model.template) {
        return el('p', { className: 'cdw-muted' }, 'No template recorded for this entry.');
      }
      if (!model.template.reactionSmiles) {
        return el('div', { className: 'cdw-structure-empty' },el('p', { className: 'cdw-warn-line' }, '⚠ No reaction structure recorded for this template.'),
          el('p', { className: 'cdw-muted' },
            'ReviewPackage v0.1.0 has no reactionSmiles on this template, and per-experiment substrate/product SMILES are not part of the contract. ',
            'Nothing is drawn from guesswork. Use "Paste reaction SMILES" to record and validate one through the Host chemistry service.'));
      }
      if (renderEntry.status === 'loading') {
        return el('div', { className: 'cdw-structure-skeleton', 'aria-busy': 'true' }, el('span', null, 'rendering structure…'));
      }
      if (renderEntry.status === 'error') {
        return el('div', { className: 'cdw-structure-empty' },el('p', { className: 'cdw-warn-line' }, '⚠ Structure renderer unavailable'),
          el('p', { className: 'cdw-muted' }, renderEntry.error || 'render/template failed'),
          el('pre', { className: 'cdw-pre cdw-smiles' }, model.template.reactionSmiles));
      }
      var source = renderEntry.dataUrl || (renderEntry.svg
        ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(renderEntry.svg)
        : null);
      if (!source) {
        return el('div', { className: 'cdw-structure-empty' },el('p', { className: 'cdw-muted' }, 'Structure not rendered yet.'),
          el('pre', { className: 'cdw-pre cdw-smiles' }, model.template.reactionSmiles));
      }
      return el('img', {
        className: 'cdw-structure',src: source,alt: 'RDKit-rendered reaction scheme with atom-map numbers',
      });
    }
    function renderTemplateCard(model) {
      var template = model.template;
      return el('section', { className: 'cdw-card', 'aria-label': 'reaction template' },el('h2', { className: 'cdw-card-title' },'Reaction template ',
          template ? el('span', { className: 'cdw-muted' }, '· rev ' + (template.revision || 1)) : null),template
          ? el('p', { className: 'cdw-template-label' }, template.label)
          : el('p', { className: 'cdw-muted' }, '—'),renderStructure(model),model.productStructure
          ? el('p', { className: 'cdw-muted cdw-product-structure' },'reviewed product structure: ',el('code', null, model.productStructure.smiles),
            model.productStructure.formula ? ' · ' + model.productStructure.formula : '',model.productStructure.stereo ? ' · ' + model.productStructure.stereo : '')
          : null,template && template.notes ? el('p', { className: 'cdw-muted cdw-template-notes' }, template.notes) : null,el('div', { className: 'cdw-row' },
          button('Paste reaction SMILES', { className: 'cdw-btn-small', onClick: model.actions.openTemplateEditor, disabled: !template, title: 'validate through the Host before accepting' }),
          button('Paste product SMILES', { className: 'cdw-btn-small', onClick: model.actions.openProductEditor, disabled: !model.focused, title: 'validate through the Host before accepting' }),
          button('Add competing outcome', { className: 'cdw-btn-small', onClick: model.actions.openCompeting, disabled: !model.focused }),
          template && template.reactionSmiles
            ? button('Edit template', { className: 'cdw-btn-small', onClick: model.actions.openTemplateEditor })
            : null));
    }
    function renderSharedConditions(model) {
      if (!model.shared || !model.shared.length) return null;
      var uniform = model.shared.filter(function (entry) { return entry.same; });
      return el('section', { className: 'cdw-card cdw-shared', 'aria-label': 'shared conditions' },
        el('h2', { className: 'cdw-card-title' }, 'Shared scaffold ', el('span', { className: 'cdw-tag' }, 'reviewed once')),
        el('p', { className: 'cdw-muted' }, uniform.length
          ? 'Identical across all ' + model.shared[0].count + ' entries.'
          : 'Partially shared: fields marked “varies” differ between entries and are reviewed per entry.'),
        el('dl', { className: 'cdw-kv' }, model.shared.map(function (entry) {
          return el('div', { key: entry.field },el('dt', null, entry.label),el('dd', null,
              entry.same ? el('span', null, entry.text) : el('span', { className: 'cdw-varies', title: entry.variants.join(' / ') }, 'varies across ' + entry.distinct + ' values')));
        })));
    }
    function yieldCells(yieldInfo) {
      var formatted = format.measureText(yieldInfo.measure);
      return {
        raw: yieldInfo.raw || '—',parsed: formatted.parsed === null ? (formatted.notReported ? 'not reported' : '—') : formatted.text,notReported: formatted.notReported,
      };
    }
    function renderTableRow(item, model) {
      var experiment = item.experiment;
      var yieldInfo = item.yieldInfo;
      var cells = yieldCells(yieldInfo);
      var active = item.index === model.focus.index;
      var conditions = item.conditions;
      var pending = model.pendingByExperiment ? model.pendingByExperiment[experiment.experimentId] : null;
      return el('tr', {
        key: 'row-' + experiment.experimentId,className: 'cdw-table-row' + (active ? ' cdw-table-row-active' : '') + (pending ? ' cdw-table-row-pending' : ''),
        onClick: function () { model.actions.focusEntry(item.index, model.focusedField); },'aria-current': active ? 'true' : undefined,
      },
      el('th', { scope: 'row', className: 'cdw-cell-entry' }, pending ? el('span', { className: 'cdw-dot cdw-dot-saving', 'aria-hidden': 'true' }) : statusDot(item.status), el('span', null, experiment.entryLabel)),
      el('td', { className: 'cdw-cell-field', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'temperature'); } }, format.conditionText(conditions, 'temperature')),
      el('td', { className: 'cdw-cell-field', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'time'); } }, format.conditionText(conditions, 'time')),
      el('td', { className: 'cdw-cell-field', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'solvent'); } }, format.conditionText(conditions, 'solvent')),
      el('td', { className: 'cdw-cell-field', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'concentration'); } }, format.conditionText(conditions, 'concentration')),
      el('td', { className: 'cdw-cell-field', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'equivalents'); } }, format.conditionText(conditions, 'equivalents')),
      el('td', { className: 'cdw-cell-yield-raw', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'yield'); } }, cells.raw),
      el('td', { className: 'cdw-cell-yield-parsed', onClick: function (event) { event.stopPropagation(); model.actions.focusEntry(item.index, 'yield'); } },
        yieldInfo.edited ? el('span', { className: 'cdw-edited', title: 'edited in this review — machine baseline kept' }, '✎ ') : null,cells.parsed),el('td', null,
        pending
          ? el('span', { className: 'cdw-saving-chip', title: 'saving ' + pending.action + ' — awaiting the Host ack' }, 'saving…')
          : statusChip(item.status),
        item.competing && item.competing.length ? el('span', { className: 'cdw-chip cdw-chip-small', title: 'competing outcomes added' }, '+' + item.competing.length + ' competing') : null));
    }
    function renderTable(model) {
      var rows = model.rows || [];
      return el('section', { className: 'cdw-card cdw-card-grow cdw-table-card', 'aria-label': 'experiment data' },
        el('h2', { className: 'cdw-card-title' }, 'Experiment data ',el('span', { className: 'cdw-muted' }, '· machine values with review status')),
        el('div', { className: 'cdw-table-wrap' },el('table', { className: 'cdw-table' },el('thead', null, el('tr', null,el('th', { scope: 'col' }, 'entry'),
              el('th', { scope: 'col' }, 'T'),el('th', { scope: 'col' }, 'time'),el('th', { scope: 'col' }, 'solvent'),el('th', { scope: 'col' }, 'conc.'),
              el('th', { scope: 'col' }, 'reagents / equiv'),el('th', { scope: 'col' }, 'yield raw'),el('th', { scope: 'col' }, 'yield parsed'),
              el('th', { scope: 'col' }, 'status'))),el('tbody', null, rows.map(function (row) {
              if (row.type === 'group') {
                return el('tr', { key: row.key, className: 'cdw-table-group' },el('td', { colSpan: 9 },el('span', { className: 'cdw-group-title' },
                      'Identical conditions · ', row.count, ' entries (', row.items[0].experiment.entryLabel, '–', row.items[row.items.length - 1].experiment.entryLabel, ')'),
                    el('span', { className: 'cdw-group-conditions' },format.conditionText(row.conditions, 'temperature'), ' · ',
                      format.conditionText(row.conditions, 'time'), ' · ',format.conditionText(row.conditions, 'solvent'), ' · ',
                      format.conditionText(row.conditions, 'concentration'))));
              }
              return renderTableRow(row.item, model);
            })))));
    }
    function editorPreview(editor) {
      if (!editor) return null;
      if (editor.field === 'yield') {
        var parsed = format.parseYieldRaw(editor.draft);
        var measure = format.measureText(parsed.measure);
        return el('div', { className: 'cdw-editor-preview' },el('span', { className: 'cdw-muted' }, 'stored raw: '), el('code', null, JSON.stringify(editor.draft)),
          el('span', { className: 'cdw-muted' }, ' · parsed: '), el('code', null, measure.text),parsed.note ? el('div', { className: 'cdw-muted' }, parsed.note) : null);
      }
      if (editor.field === 'temperature' || editor.field === 'time' || editor.field === 'concentration') {
        var condition = format.parseMeasureRaw(editor.draft, editor.field === 'temperature' ? '°C' : editor.field === 'time' ? 'h' : 'mol/L');
        return el('div', { className: 'cdw-editor-preview' },condition
            ? el('span', null,'raw ', el('code', null, condition.raw),
              ' · parsed ', el('code', null, condition.value === null ? 'not parsed' : formatNumber(condition.value) + (condition.unit ? ' ' + condition.unit : '')),
              condition.note ? el('div', { className: 'cdw-muted' }, condition.note) : null)
            : el('span', { className: 'cdw-muted' }, 'empty value'));
      }
      if (editor.field === 'solvent' || editor.field === 'equivalents') {
        return el('div', { className: 'cdw-editor-preview cdw-muted' },editor.field === 'equivalents'
            ? 'Stored verbatim in conditions.other.reagentsRaw — no species, amount or role is inferred.'
            : 'Stored as one solvent name verbatim.');
      }
      return null;
    }
    function renderChemValidation(editor) {
      if (editor.field !== 'productSmiles' && editor.field !== 'reactionSmiles') return null;
      if (editor.validating) return el('p', { className: 'cdw-muted' }, 'validating through Host chemistry service…');
      if (editor.error) {
        return el('div', { className: 'cdw-validation cdw-validation-error' },el('div', null, '⚠ ', editor.error),
          el('div', { className: 'cdw-muted' }, 'The structure cannot be accepted until the Host validates it. Nothing is stored on failure.'));
      }
      if (!editor.validation) return el('p', { className: 'cdw-muted' }, 'Paste SMILES or a Molfile; validation runs through the Host chemistry service.');
      var v = editor.validation;
      return el('div', { className: v.valid ? 'cdw-validation cdw-validation-ok' : 'cdw-validation cdw-validation-error' },
        el('div', null, v.valid ? '✓ structure validated' : '⚠ structure rejected'),el('dl', { className: 'cdw-kv' },
          el('div', null, el('dt', null, 'canonical SMILES'), el('dd', null, el('code', null, v.canonicalSmiles || '—'))),
          el('div', null, el('dt', null, 'formula'), el('dd', null, v.formula || 'not reported')),
          el('div', null, el('dt', null, 'stereo'), el('dd', null, v.stereo || 'not reported'))),v.error ? el('div', { className: 'cdw-muted' }, v.error) : null);
    }
    function renderEditor(model) {
      var editor = model.editor;
      if (!editor) return null;
      var isStructure = editor.field === 'productSmiles' || editor.field === 'reactionSmiles';
      var multiline = isStructure || editor.field === 'equivalents';
      var input = multiline
        ? el('textarea', {
          className: 'cdw-input cdw-textarea',rows: isStructure ? 5 : 3,spellCheck: false,value: editor.draft,
          autoFocus: true,'aria-label': (FIELD_LABELS[editor.field] || editor.field) + ' editor',
          onChange: function (event) { model.actions.updateEditor(event.target.value); },onKeyDown: function (event) {
            if (event.key === 'Escape') { event.stopPropagation(); model.actions.closeEditor(); }
            if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); model.actions.saveEditor(); }
          },
        })
        : el('input', {
          className: 'cdw-input',type: 'text',spellCheck: false,value: editor.draft,
          autoFocus: true,'aria-label': (FIELD_LABELS[editor.field] || editor.field) + ' editor',
          onChange: function (event) { model.actions.updateEditor(event.target.value); },onKeyDown: function (event) {
            if (event.key === 'Escape') { event.stopPropagation(); model.actions.closeEditor(); }
            if (event.key === 'Enter') { event.preventDefault(); model.actions.saveEditor(); }
          },
        });
      var canSave = !isStructure || Boolean(editor.validation && editor.validation.valid && editor.validation.canonicalSmiles);
      return el('section', { className: 'cdw-card cdw-editor', 'aria-label': 'field editor' },
        el('h2', { className: 'cdw-card-title' }, 'Edit ', FIELD_LABELS[editor.field] || editor.field,
          el('span', { className: 'cdw-muted' }, ' · entry ' + (model.focused ? model.focused.entryLabel : '—'))),editor.templateWarning
          ? el('p', { className: 'cdw-warn-line' }, '⚠ ', editor.templateWarning)
          : null,el('div', { className: 'cdw-row cdw-row-end' },button('Cancel', { className: 'cdw-btn-small', onClick: model.actions.closeEditor }, 'Cancel'),
          button('Accept', {
            className: 'cdw-btn-small cdw-btn-primary',onClick: model.actions.saveEditor,disabled: !canSave,
            title: canSave ? 'append an edit ReviewEvent' : (isStructure ? 'validated structure required' : ''),
          }, isStructure ? 'Accept validated structure' : 'Accept edit')),input,editorPreview(editor),renderChemValidation(editor),
        el('p', { className: 'cdw-muted cdw-editor-hint' },isStructure
            ? 'Validation is mandatory. The machine baseline is immutable: accepting records a review revision, not an overwrite.'
            : isStructure ? '' : 'Enter accepts · Esc cancels. The machine baseline is immutable: edits create a review revision.'));
    }
    function renderRightColumn(model) {
      return el('div', { className: 'cdw-col cdw-col-right' },renderTemplateCard(model),renderSharedConditions(model),renderEditor(model),
        renderTable(model));
    }
    function renderActionBar(model) {
      var disabled = model.phase !== 'ready' || !model.focused;
      function action(label, keyHint, onClick, title, extraClass) {
        return el('button', {
          type: 'button',className: 'cdw-action' + (extraClass ? ' ' + extraClass : ''),onClick: onClick,disabled: disabled,
          title: title,
        }, kbd(keyHint), el('span', null, label));
      }
      return el('footer', { className: 'cdw-actionbar' },el('div', { className: 'cdw-actionbar-actions' },
          action('confirm + next', 'A', model.actions.doConfirm, 'confirm the focused field and advance'),
          action('edit', 'E', model.actions.openFocusedEditor, 'edit the focused field'),action('reject', 'R', model.actions.openReject, 'reject with an error category'),
          action('defer', 'D', model.actions.doDefer, 'defer this entry'),action('next', 'N', model.actions.doNext, 'advance without changing data'),
          action('add missed', 'S', model.actions.openAdd, 'record a missed experiment'),
          action('shortcuts', '?', model.actions.openHelp, 'show the keyboard shortcut sheet')),el('div', { className: 'cdw-actionbar-status' },
          el('span', { className: 'cdw-muted' },model.focused
              ? 'entry ' + model.focused.entryLabel + ' · field ' + (FIELD_LABELS[model.focusedField] || model.focusedField)
              : 'no entry focused'),model.mock
            ? el('span', { className: 'cdw-muted', title: 'the bundled demo is not persisted' }, 'simulated — not persisted')
            : null,model.pendingCount
            ? el('span', { className: 'cdw-saving' }, String(model.pendingCount), ' awaiting Host ack')
            : null,model.access && model.access.error
            ? el('span', { className: 'cdw-save-error', title: model.access.error },(model.access.code ? model.access.code + ': ' : ''),model.access.error,' ',
              button('Retry save', { className: 'cdw-btn-small', onClick: model.actions.retryQueue }, 'Retry save'))
            : null));
    }
    function renderHelpOverlay(model) {
      var shortcuts = [
        ['A', 'confirm focused field and advance'],['E', 'edit the focused field'],['R', 'reject (category picker; 1–9 / 0 pick, Esc cancels)'],['D', 'defer this entry'],
        ['N', 'next entry without changing data'],['S', 'add a missed experiment'],['J / ↓', 'next entry'],['K / ↑', 'previous entry'],
        ['?', 'this shortcut sheet'],['Esc', 'close any overlay / cancel the editor'],['Enter', 'accept the open field editor'],
      ];
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'keyboard shortcuts' },el('h2', null, 'Keyboard shortcuts'),
          el('p', { className: 'cdw-muted' }, 'Shortcuts are ignored while a text input, textarea or select is focused.'),
          el('dl', { className: 'cdw-shortcuts' }, shortcuts.map(function (entry) {
            return el('div', { key: entry[0] }, el('dt', null, kbd(entry[0])), el('dd', null, entry[1]));
          })),el('div', { className: 'cdw-row cdw-row-end' },button('Close', { onClick: model.actions.closeOverlay }, 'Close'))));
    }
    function renderRejectOverlay(model) {
      var overlay = model.overlay || {};
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'reject with error category' },
          el('h2', null, 'Reject entry ', model.focused ? model.focused.entryLabel : ''),
          el('p', { className: 'cdw-muted' }, 'The rejection is recorded with an error category for the learning loop. Nothing is deleted; rejected rows stay visible and counted.'),
          el('ol', { className: 'cdw-category-list' }, ERROR_CATEGORIES.map(function (category, index) {
            return el('li', { key: category },el('button', {
                type: 'button',className: 'cdw-category' + (overlay.category === category ? ' cdw-category-active' : ''),
                onClick: function () { model.actions.rejectWith(category); },
              }, el('kbd', null, index === 9 ? '0' : String(index + 1)), el('span', null, category)));
          })),el('div', { className: 'cdw-row' },el('input', {
              className: 'cdw-input',type: 'text',placeholder: 'optional note (what is wrong?)',value: overlay.note || '',
              'aria-label': 'rejection note',onChange: function (event) { model.actions.setOverlayNote(event.target.value); },
            })),el('div', { className: 'cdw-row cdw-row-end' },button('Cancel', { onClick: model.actions.closeOverlay }, 'Cancel (Esc)'))));
    }
    function renderAddOverlay(model) {
      var overlay = model.overlay || {};
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'add a missed experiment' },el('h2', null, 'Add a missed experiment'),
          el('p', { className: 'cdw-muted' },
            'The new experiment starts at needs review with no conditions and no evidence. Absence is recorded explicitly; nothing is invented.'),
          el('label', { className: 'cdw-label' }, 'Entry label',el('input', {
              className: 'cdw-input', type: 'text', value: overlay.entryLabel || '', autoFocus: true,placeholder: 'e.g. 24 (or 24b)',
              onChange: function (event) { model.actions.setOverlayField('entryLabel', event.target.value); },
              onKeyDown: function (event) { if (event.key === 'Enter') { event.preventDefault(); model.actions.submitAddExperiment(); } },
            })),el('label', { className: 'cdw-label' }, 'Note',el('input', {
              className: 'cdw-input', type: 'text', value: overlay.note || '',placeholder: 'why was this entry missed?',
              onChange: function (event) { model.actions.setOverlayField('note', event.target.value); },
            })),el('div', { className: 'cdw-row cdw-row-end' },button('Cancel', { onClick: model.actions.closeOverlay }, 'Cancel'),
            button('Add experiment', { className: 'cdw-btn-primary', onClick: model.actions.submitAddExperiment }, 'Add experiment'))));
    }
    function renderCompetingOverlay(model) {
      var overlay = model.overlay || {};
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'add a competing outcome' },el('h2', null, 'Add a competing outcome'),
          el('p', { className: 'cdw-muted' }, 'Recorded with role "competing" and needs review. The raw yield cell is kept verbatim.'),
          el('label', { className: 'cdw-label' }, 'Product name (optional)',el('input', {
              className: 'cdw-input', type: 'text', value: overlay.productName || '', autoFocus: true,
              onChange: function (event) { model.actions.setOverlayField('productName', event.target.value); },
            })),el('label', { className: 'cdw-label' }, 'Yield cell (verbatim)',el('input', {
              className: 'cdw-input', type: 'text', value: overlay.raw || '', placeholder: 'e.g. 12% or <5%',
              onChange: function (event) { model.actions.setOverlayField('raw', event.target.value); },
            })),el('div', { className: 'cdw-row cdw-row-end' },button('Cancel', { onClick: model.actions.closeOverlay }, 'Cancel'),
            button('Add competing outcome', { className: 'cdw-btn-primary', onClick: model.actions.submitCompetingOutcome }, 'Add competing outcome'))));
    }
    function renderSourceOverlay(model) {
      var pkg = model.pkg || {};
      var files = (pkg.meta && Array.isArray(pkg.meta.sourceFiles)) ? pkg.meta.sourceFiles : [];
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'attach source PDF' },el('h2', null, 'Attach the source PDF'),
          el('p', null, 'This workbench cannot open a native file picker (the DSH client half has no upload channel). Attach the paper by placing it where the extraction pipeline can see it, then rerun extraction.'),
          el('p', { className: 'cdw-warn-line' }, 'No page text, quote, caption or page number is shown until a page-level source is attached. Seed-row anchors are provenance evidence only.'),
          el('h3', null, 'Recorded source files'),files.length
            ? el('ul', { className: 'cdw-path-list' }, files.map(function (file, index) {
              return el('li', { key: 'file-' + index }, el('code', { className: 'cdw-path' }, file.path), ' (', file.kind, ')');
            }))
            : el('p', { className: 'cdw-muted' }, 'No sourceFiles recorded in the package.'),el('h3', null, 'Where to drop the PDF'),
          el('p', null, 'Place the paper PDF next to the source workbook listed above (or in the project working directory), keep the same DOI, then rerun the ChemData extraction so the package gains page anchors.'),
          el('div', { className: 'cdw-row cdw-row-end' },button('Close', { onClick: model.actions.closeOverlay }, 'Close'))));
    }
    function renderProvenanceOverlay(model) {
      var pkg = model.pkg || {};
      var provenance = pkg.provenance || {};
      var coverage = Array.isArray(pkg.coverage) ? pkg.coverage : [];
      var flags = Array.isArray(pkg.flags) ? pkg.flags : [];
      return el('div', { className: 'cdw-overlay', role: 'presentation', onMouseDown: function (event) { if (event.target === event.currentTarget) model.actions.closeOverlay(); } },
        el('div', { className: 'cdw-dialog cdw-dialog-wide', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'provenance' },el('h2', null, 'Provenance'),
          el('dl', { className: 'cdw-kv' },el('div', null, el('dt', null, 'model'), el('dd', null, provenance.modelId || 'not recorded')),
            el('div', null, el('dt', null, 'skill version'), el('dd', null, provenance.skillVersion || 'not recorded')),
            el('div', null, el('dt', null, 'run id'), el('dd', null, pkg.runId || 'not recorded')),
            el('div', null, el('dt', null, 'package revision'), el('dd', null, String(pkg.revision || '—'))),
            el('div', null, el('dt', null, 'created at'), el('dd', null, provenance.createdAt || 'not recorded')),
            el('div', null, el('dt', null, 'prompt version'), el('dd', null, provenance.promptVersion || 'not recorded')),
            el('div', null, el('dt', null, 'trajectory ref'), el('dd', { className: 'cdw-path' }, provenance.trajectoryRef || 'not recorded')),
            el('div', null, el('dt', null, 'tool versions'),el('dd', null, Array.isArray(provenance.toolVersions) && provenance.toolVersions.length
                ? provenance.toolVersions.map(function (tool) { return tool.name + '@' + tool.version; }).join(', ')
                : 'none recorded')),el('div', null, el('dt', null, 'generated tool refs'),
              el('dd', null, Array.isArray(provenance.generatedToolRefs) && provenance.generatedToolRefs.length
                ? provenance.generatedToolRefs.join(', ') : 'none recorded'))),el('h3', null, 'Coverage gaps'),coverage.length
            ? el('ul', { className: 'cdw-coverage' }, coverage.map(function (entry, index) {
              return el('li', { key: 'coverage-' + index, className: 'cdw-coverage-' + entry.status },el('span', { className: 'cdw-coverage-status' }, entry.status), ' ',
                el('span', null, entry.sourceId + ' (' + entry.kind + ')'), ' — ', entry.note || '');
            }))
            : el('p', { className: 'cdw-muted' }, 'No coverage entries recorded.'),el('h3', null, 'Package flags'),flags.length
            ? el('ul', { className: 'cdw-flag-list' }, flags.map(function (flag) {
              return el('li', { key: flag.flagId, className: 'cdw-flag cdw-flag-' + (flag.severity || 'warning') },
                el('span', { className: 'cdw-flag-code' }, flag.code || flag.flagId), el('span', null, flag.message));
            }))
            : el('p', { className: 'cdw-muted' }, 'No flags recorded.'),el('div', { className: 'cdw-row cdw-row-end' },
            button('Close', { onClick: model.actions.closeOverlay }, 'Close'))));
    }
    function renderOverlay(model) {
      var overlay = model.overlay;
      if (!overlay) return null;
      if (overlay.kind === 'help') return renderHelpOverlay(model);
      if (overlay.kind === 'reject') return renderRejectOverlay(model);
      if (overlay.kind === 'add') return renderAddOverlay(model);
      if (overlay.kind === 'competing') return renderCompetingOverlay(model);
      if (overlay.kind === 'source') return renderSourceOverlay(model);
      if (overlay.kind === 'provenance') return renderProvenanceOverlay(model);
      return null;
    }
    function renderLoading() {
      return el('div', { className: 'cdw-root cdw-root-loading' },el('style', null, WORKBENCH_CSS),el('div', { className: 'cdw-loading-card' },
          el('div', { className: 'cdw-skeleton cdw-skeleton-title' }),el('div', { className: 'cdw-skeleton' }),el('div', { className: 'cdw-skeleton' }),
          el('p', { className: 'cdw-muted' }, 'Loading review packages…')));
    }
    function renderPhaseMessage(model) {
      var empty = model.phase === 'empty';
      var failed = model.phase === 'error';
      return el('div', { className: 'cdw-root' },el('style', null, WORKBENCH_CSS),el('div', { className: 'cdw-empty' },
          el('h1', null, empty ? 'No review packages in this project' : 'Review host unavailable'),el('p', null, empty
            ? 'The Host returned an empty paper list. Run the ChemData extraction for a paper (or add a ReviewPackage to the project) and retry.'
            : 'The workbench could not read the review package: ' + (model.hostError || 'unknown error')),failed
            ? el('p', { className: 'cdw-muted' }, 'You can retry the Host, or inspect the bundled demo package (mock data, nothing persisted).')
            : null,el('div', { className: 'cdw-row' },button('Retry', { className: 'cdw-btn-primary', onClick: model.actions.retryLoad }, 'Retry'),
            failed ? button('Open demo data', { onClick: model.actions.loadDemo }, 'Open demo data') : null)));
    }
    function renderApp(model, actions) {
      var view = Object.assign({}, model, { actions: actions || makeNoopActions() });
      if (view.phase === 'loading') return renderLoading();
      if (view.phase === 'empty' || view.phase === 'error') return renderPhaseMessage(view);
      var banners = renderBanner(view);
      return el('div', { className: 'cdw-root' },el('style', null, WORKBENCH_CSS),el('div', { className: 'cdw-app' },renderHeader(view),
          banners.length ? el('div', { className: 'cdw-banners' }, banners) : null,el('div', { className: 'cdw-body' },el('div', { className: 'cdw-col cdw-col-left' },
              renderPaperList(view),renderEntryList(view)),renderEvidence(view),renderRightColumn(view)),
          renderActionBar(view),el('div', { className: 'cdw-live', role: 'status', 'aria-live': 'polite' }, view.notice || ''),renderOverlay(view)));
    }
    function makeNoopActions() {
      var noop = function () {};
      return {
        focusEntry: noop, selectPaper: noop, retryLoad: noop, loadDemo: noop, retryQueue: noop,openProvenance: noop, openSource: noop, doExport: noop,
        doConfirm: noop, openFocusedEditor: noop, openReject: noop, doDefer: noop, doNext: noop,
        openAdd: noop, openHelp: noop, openTemplateEditor: noop, openProductEditor: noop, openCompeting: noop,
        closeOverlay: noop, closeEditor: noop, updateEditor: noop, saveEditor: noop,rejectWith: noop, setOverlayNote: noop, setOverlayField: noop,
        submitAddExperiment: noop, submitCompetingOutcome: noop,
      };
    }
    /* =========================================================================
     * SECTION 11 — styles (theme tokens only; component-local <style>)
     * ========================================================================= */
var WORKBENCH_CSS = [
      '.cdw-root{height:100%;min-height:0;display:flex;flex-direction:column;color:var(--dsw-alias-label-primary);background:var(--dsw-alias-bg-base);font:inherit;position:relative;contain:layout style;}.cdw-root *{box-sizing:border-box;}.cdw-root :focus-visible{outline:var(--dsw-focus-ring-width,2px) solid var(--dsw-focus-ring-color);outline-offset:2px;}.cdw-app{height:100%;min-height:0;display:flex;flex-direction:column;}',
      '.cdw-header{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;padding:10px 14px;border-bottom:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-1);}.cdw-crumbs{display:flex;align-items:baseline;gap:7px;min-width:0;flex:1 1 320px;font-size:13px;}.cdw-crumb-project{font-weight:600;letter-spacing:.02em;}.cdw-crumb-sep{color:var(--dsw-alias-label-tertiary);}',
      '.cdw-crumb-paper{color:var(--dsw-alias-label-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:34ch;}.cdw-crumb-table{color:var(--dsw-alias-label-secondary);white-space:nowrap;}.cdw-header-meta{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:12px;color:var(--dsw-alias-label-secondary);}',
      '.cdw-machine-badge{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px;padding:2px 6px;border:1px solid var(--dsw-alias-border-l2);border-radius:4px;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary);}.cdw-progress strong{color:var(--dsw-alias-state-success-primary);font-size:13px;}.cdw-chip-row{display:inline-flex;flex-wrap:wrap;gap:4px;}',
      '.cdw-chip{display:inline-flex;align-items:center;gap:4px;padding:2px 7px;border:1px solid var(--dsw-alias-border-l1);border-radius:999px;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary);font-size:11px;white-space:nowrap;}',
      '.cdw-chip-live{color:var(--dsw-alias-state-success-primary);border-color:var(--dsw-alias-state-success-secondary);}.cdw-chip-error{color:var(--dsw-alias-state-error-primary);border-color:var(--dsw-alias-state-error-secondary);}',
      '.cdw-chip-small{font-size:10px;margin-left:4px;}.cdw-header-actions{display:inline-flex;align-items:center;gap:6px;margin-left:auto;}.cdw-save-state{font-size:11px;color:var(--dsw-alias-label-tertiary);min-width:88px;}.cdw-banners{display:flex;flex-direction:column;gap:0;}.cdw-banner{padding:7px 14px;font-size:12px;border-bottom:1px solid var(--dsw-alias-border-l1);display:flex;flex-wrap:wrap;align-items:center;gap:8px;}',
      '.cdw-banner-warn{background:var(--dsw-alias-state-warn-tertiary);color:var(--dsw-alias-state-warn-label);}.cdw-banner-info{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary);}.cdw-banner-error{background:var(--dsw-alias-state-error-secondary);color:var(--dsw-alias-label-primary);}',
      '.cdw-body{flex:1 1 auto;min-height:0;display:grid;grid-template-columns:250px minmax(260px,.95fr) minmax(430px,1.45fr);gap:10px;padding:10px;overflow:hidden;}.cdw-col{display:flex;flex-direction:column;gap:10px;min-height:0;min-width:0;}',
      '.cdw-col-left{overflow:auto;}.cdw-col-evidence{overflow:auto;}.cdw-col-right{overflow:auto;}.cdw-card{background:var(--dsw-alias-bg-layer-1);border:1px solid var(--dsw-alias-border-l1);border-radius:8px;padding:10px;min-width:0;}',
      '.cdw-card-grow{flex:1 1 auto;min-height:0;}.cdw-card-title{margin:0 0 8px;font-size:12px;font-weight:600;letter-spacing:.03em;color:var(--dsw-alias-label-primary);display:flex;flex-wrap:wrap;align-items:baseline;gap:5px;}',
      '.cdw-muted{color:var(--dsw-alias-label-tertiary);font-size:11.5px;line-height:1.5;margin:0;}.cdw-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:6px;}.cdw-row-end{justify-content:flex-end;}.cdw-btn{font:inherit;font-size:12px;padding:4px 9px;border-radius:5px;border:1px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary);cursor:pointer;}',
      '.cdw-btn:hover:not(:disabled){background:var(--dsw-alias-interactive-bg-hover);}.cdw-btn:disabled{opacity:.45;cursor:not-allowed;}.cdw-btn-small{font-size:11px;padding:3px 7px;}.cdw-btn-primary{background:var(--dsw-alias-button-primary-fill);border-color:var(--dsw-alias-button-primary-fill);color:var(--dsw-alias-label-on-color);}.cdw-btn-primary:hover:not(:disabled){background:var(--dsw-alias-button-primary-hover);}',
      '.cdw-paper-list,.cdw-entry-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px;}.cdw-paper{width:100%;text-align:left;font:inherit;background:transparent;border:1px solid transparent;border-radius:6px;padding:5px 7px;cursor:pointer;color:inherit;display:grid;grid-template-columns:auto 1fr;gap:2px 6px;align-items:baseline;}',
      '.cdw-paper:hover{background:var(--dsw-alias-interactive-bg-hover);}.cdw-paper-active{background:var(--dsw-alias-interactive-bg-active);border-color:var(--dsw-alias-border-selected);}.cdw-paper-id{font-weight:600;font-size:12.5px;}',
      '.cdw-paper-sub{font-size:11px;color:var(--dsw-alias-label-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}.cdw-paper-counts{grid-column:1 / -1;font-size:10.5px;color:var(--dsw-alias-label-tertiary);}.cdw-entry-list{overflow:auto;padding-right:2px;}',
      '.cdw-entry{width:100%;text-align:left;font:inherit;background:transparent;border:1px solid transparent;border-radius:6px;padding:4px 6px;cursor:pointer;color:inherit;display:grid;grid-template-columns:auto auto 1fr auto;gap:2px 7px;align-items:center;}',
      '.cdw-entry:hover{background:var(--dsw-alias-interactive-bg-hover);}.cdw-entry-active{background:var(--dsw-alias-interactive-bg-active);border-color:var(--dsw-alias-border-selected);}.cdw-entry-label{font-size:12.5px;font-weight:600;font-variant-numeric:tabular-nums;}.cdw-entry-sub{font-size:10.5px;color:var(--dsw-alias-label-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.cdw-entry-yield{font-size:11px;color:var(--dsw-alias-label-secondary);font-variant-numeric:tabular-nums;}.cdw-flag-count{grid-column:1 / -1;font-size:10px;color:var(--dsw-alias-state-warn-primary);}.cdw-dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:0 0 auto;border:1px solid currentColor;}.cdw-dot-machine{background:var(--dsw-alias-label-tertiary);color:var(--dsw-alias-label-tertiary);}',
      '.cdw-dot-review{background:var(--dsw-alias-state-warn-primary);color:var(--dsw-alias-state-warn-primary);}.cdw-dot-confirmed{background:var(--dsw-alias-state-success-primary);color:var(--dsw-alias-state-success-primary);}.cdw-dot-rejected{background:var(--dsw-alias-state-error-primary);color:var(--dsw-alias-state-error-primary);}.cdw-dot-deferred{background:transparent;color:var(--dsw-alias-label-tertiary);}.cdw-dot-saving{background:transparent;border-style:dashed;color:var(--dsw-alias-state-business-primary);animation:cdw-pulse 1.1s ease-in-out infinite;}.cdw-saving{color:var(--dsw-alias-state-business-primary);}.cdw-saving-chip{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:var(--dsw-alias-state-business-primary);white-space:nowrap;}.cdw-chip-saving{color:var(--dsw-alias-state-business-primary);border-color:var(--dsw-alias-state-business-primary);}.cdw-entry-pending{opacity:.85;}.cdw-table-row-pending{background:var(--dsw-alias-bg-layer-2);}@keyframes cdw-pulse{0%,100%{opacity:.45}50%{opacity:1}}',
      '.cdw-status{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:var(--dsw-alias-label-secondary);white-space:nowrap;}.cdw-flag-list{list-style:none;margin:0 0 8px;padding:0;display:flex;flex-direction:column;gap:4px;max-height:190px;overflow:auto;}',
      '.cdw-flag{display:flex;gap:6px;font-size:11px;line-height:1.45;border-left:3px solid var(--dsw-alias-border-l2);padding:3px 6px;background:var(--dsw-alias-bg-layer-2);border-radius:0 4px 4px 0;}.cdw-flag-warning{border-left-color:var(--dsw-alias-state-warn-primary);}.cdw-flag-error{border-left-color:var(--dsw-alias-state-error-primary);}.cdw-flag-info{border-left-color:var(--dsw-alias-state-business-primary);}',
      '.cdw-flag-code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10px;color:var(--dsw-alias-label-tertiary);white-space:nowrap;}.cdw-evidence-empty,.cdw-evidence-page,.cdw-evidence-seed{display:flex;flex-direction:column;gap:7px;}.cdw-warn-title{font-weight:600;color:var(--dsw-alias-state-warn-primary);font-size:12.5px;}',
      '.cdw-warn-line{color:var(--dsw-alias-state-warn-primary);font-size:11.5px;line-height:1.5;margin:0;}.cdw-seed-title{color:var(--dsw-alias-label-primary);font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11.5px;}',
      '.cdw-seed-note{color:var(--dsw-alias-state-warn-primary);font-size:11px;line-height:1.5;margin:0;}.cdw-kv{display:flex;flex-direction:column;gap:3px;margin:0;font-size:11.5px;}.cdw-kv > div{display:grid;grid-template-columns:110px 1fr;gap:8px;}',
      '.cdw-kv dt{color:var(--dsw-alias-label-tertiary);}.cdw-kv dd{margin:0;min-width:0;overflow-wrap:anywhere;}.cdw-path{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;overflow-wrap:anywhere;}',
      '.cdw-pre{margin:0;padding:7px;border-radius:5px;background:var(--dsw-alias-bg-layer-2);border:1px solid var(--dsw-alias-border-l1);font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere;max-height:42vh;overflow:auto;}',
      '.cdw-page-text{max-height:56vh;}.cdw-quote{margin:0;padding:6px 9px;border-left:3px solid var(--dsw-alias-state-success-primary);background:var(--dsw-alias-bg-layer-2);font-size:12px;line-height:1.55;}.cdw-quote mark,.cdw-page-text mark{background:var(--dsw-alias-bg-document-selection);color:var(--dsw-alias-label-primary);border-radius:2px;padding:0 1px;}',
      '.cdw-evidence-meta{display:flex;align-items:baseline;gap:6px;font-size:11px;color:var(--dsw-alias-label-secondary);}.cdw-template-label{margin:0 0 6px;font-size:12px;line-height:1.45;}.cdw-template-notes{margin-top:6px;}.cdw-product-structure code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;overflow-wrap:anywhere;}',
      '.cdw-structure{max-width:100%;max-height:210px;display:block;margin:2px auto;background:var(--dsw-alias-bg-layer-2);border-radius:5px;}.cdw-smiles{max-height:96px;}.cdw-structure-empty{display:flex;flex-direction:column;gap:5px;}',
      '.cdw-structure-skeleton{height:150px;border-radius:6px;background:var(--dsw-alias-bg-skeleton);border:1px solid var(--dsw-alias-border-l1);display:flex;align-items:center;justify-content:center;color:var(--dsw-alias-label-tertiary);font-size:11.5px;}',
      '.cdw-shared .cdw-tag{font-size:10px;font-weight:500;color:var(--dsw-alias-state-success-primary);border:1px solid currentColor;border-radius:999px;padding:0 6px;}.cdw-varies{color:var(--dsw-alias-state-warn-primary);}',
      '.cdw-table-card{overflow:hidden;display:flex;flex-direction:column;}.cdw-table-wrap{overflow:auto;min-height:0;flex:1 1 auto;}.cdw-table{width:100%;border-collapse:collapse;font-size:11.5px;font-variant-numeric:tabular-nums;}.cdw-table th,.cdw-table td{text-align:left;padding:4px 6px;border-bottom:1px solid var(--dsw-alias-border-l1);vertical-align:top;white-space:nowrap;}',
      '.cdw-table thead th{position:sticky;top:0;z-index:1;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-tertiary);font-weight:500;font-size:10.5px;text-transform:lowercase;}.cdw-table tbody tr{cursor:pointer;}',
      '.cdw-table tbody tr:hover{background:var(--dsw-alias-interactive-bg-hover);}.cdw-table-row-active{background:var(--dsw-alias-interactive-bg-active);}.cdw-table-row-active th{box-shadow:inset 2px 0 0 var(--dsw-alias-brand-primary);}',
      '.cdw-table-row th{font-weight:600;white-space:nowrap;}.cdw-cell-entry{display:flex;align-items:center;gap:5px;}.cdw-cell-field{max-width:15ch;overflow:hidden;text-overflow:ellipsis;}.cdw-cell-yield-parsed{color:var(--dsw-alias-label-secondary);}',
      '.cdw-edited{color:var(--dsw-alias-state-warn-primary);}.cdw-table-group td{background:var(--dsw-alias-bg-layer-2);border-top:1px solid var(--dsw-alias-border-l2);border-bottom:1px solid var(--dsw-alias-border-l2);white-space:normal;}',
      '.cdw-group-title{font-weight:600;font-size:11px;color:var(--dsw-alias-label-secondary);margin-right:8px;}.cdw-group-conditions{font-size:11px;color:var(--dsw-alias-label-tertiary);}.cdw-editor{border-color:var(--dsw-alias-border-selected);}',
      '.cdw-input{width:100%;font:inherit;font-size:12px;padding:5px 7px;border-radius:5px;border:1px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary);}.cdw-input:focus{border-color:var(--dsw-alias-border-selected);}.cdw-textarea{resize:vertical;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px;line-height:1.5;}',
      '.cdw-label{display:flex;flex-direction:column;gap:4px;margin-top:7px;font-size:11px;color:var(--dsw-alias-label-secondary);}.cdw-editor-preview{font-size:11px;color:var(--dsw-alias-label-secondary);line-height:1.6;margin-top:5px;}',
      '.cdw-editor-preview code{font-size:11px;}.cdw-editor-hint{margin-top:6px;}.cdw-validation{font-size:11.5px;line-height:1.5;border-radius:5px;padding:6px 8px;margin-top:6px;border:1px solid var(--dsw-alias-border-l2);}.cdw-validation-ok{border-color:var(--dsw-alias-state-success-secondary);background:var(--dsw-alias-state-success-tertiary);}.cdw-validation-error{border-color:var(--dsw-alias-state-error-secondary);}',
      '.cdw-actionbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;padding:7px 12px;border-top:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-1);}.cdw-actionbar-actions{display:flex;flex-wrap:wrap;gap:5px;}',
      '.cdw-action{display:inline-flex;align-items:center;gap:5px;font:inherit;font-size:11.5px;padding:3px 8px;border-radius:5px;border:1px solid var(--dsw-alias-border-l1);background:transparent;color:var(--dsw-alias-label-secondary);cursor:pointer;}.cdw-action:hover:not(:disabled){background:var(--dsw-alias-interactive-bg-hover);color:var(--dsw-alias-label-primary);}.cdw-action:disabled{opacity:.4;cursor:not-allowed;}',
      '.cdw-kbd{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10px;line-height:1;padding:2px 4px;border:1px solid var(--dsw-alias-border-l2);border-bottom-width:2px;border-radius:3px;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary);}',
      '.cdw-actionbar-status{margin-left:auto;display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;}.cdw-save-error{color:var(--dsw-alias-state-error-primary);}.cdw-overlay{position:fixed;inset:0;z-index:60;background:var(--dsw-alias-bg-mask-3);display:flex;align-items:center;justify-content:center;padding:24px;}',
      '.cdw-dialog{width:min(560px,100%);max-height:86vh;overflow:auto;background:var(--dsw-alias-bg-overlay);border:1px solid var(--dsw-alias-border-l2);border-radius:10px;box-shadow:var(--dsw-elevation-prominent);padding:16px;color:var(--dsw-alias-label-primary);font-size:12.5px;line-height:1.5;}',
      '.cdw-dialog-wide{width:min(760px,100%);}.cdw-dialog h2{margin:0 0 8px;font-size:14px;}.cdw-dialog h3{margin:12px 0 5px;font-size:12px;color:var(--dsw-alias-label-secondary);}.cdw-dialog p{margin:0 0 7px;}.cdw-shortcuts{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;margin:8px 0;}.cdw-shortcuts > div{display:contents;}.cdw-shortcuts dt{margin:0;}.cdw-shortcuts dd{margin:0;color:var(--dsw-alias-label-secondary);}',
      '.cdw-category-list{list-style:none;margin:6px 0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:4px;}.cdw-category{width:100%;display:flex;align-items:center;gap:7px;font:inherit;font-size:12px;text-align:left;padding:5px 8px;border-radius:5px;border:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary);cursor:pointer;}',
      '.cdw-category:hover,.cdw-category:focus-visible{background:var(--dsw-alias-interactive-bg-hover);}.cdw-category-active{border-color:var(--dsw-alias-border-selected);}.cdw-path-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;}.cdw-coverage{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;font-size:11.5px;}',
      '.cdw-coverage li{padding:3px 6px;border-left:3px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-layer-2);}.cdw-coverage-skipped{border-left-color:var(--dsw-alias-state-warn-primary);}.cdw-coverage-failed{border-left-color:var(--dsw-alias-state-error-primary);}.cdw-coverage-status{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10px;color:var(--dsw-alias-label-tertiary);}',
      '.cdw-empty{height:100%;display:flex;flex-direction:column;align-items:flex-start;justify-content:center;gap:8px;padding:48px;max-width:640px;}.cdw-empty h1{font-size:18px;margin:0;}.cdw-root-loading{display:flex;align-items:center;justify-content:center;}.cdw-loading-card{width:min(420px,90%);display:flex;flex-direction:column;gap:8px;}.cdw-skeleton{height:14px;border-radius:4px;background:var(--dsw-alias-bg-skeleton);}',
      '.cdw-skeleton-title{height:22px;width:60%;}.cdw-live{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0;}@media (max-width:1100px){.cdw-body{grid-template-columns:220px minmax(220px,1fr) minmax(320px,1.2fr);}}@media (max-width:860px){.cdw-body{grid-template-columns:1fr;overflow:auto;}.cdw-col-left,.cdw-col-evidence,.cdw-col-right{overflow:visible;}}',
    ].join('\n');
    /* =========================================================================
     * SECTION 12 — workbench component (the only stateful component)
     * ========================================================================= */
    function Workbench() {
      var [reloadKey, setReloadKey] = React.useState(0);
      var [demoRequested, setDemoRequested] = React.useState(false);
      var [phase, setPhase] = React.useState('loading');
      var [papers, setPapers] = React.useState([]);
      var [pkg, setPkg] = React.useState(null);
      var [reviewState, setReviewState] = React.useState(null);
      var [now, setNow] = React.useState(Date.now());
      var [mockMode, setMockMode] = React.useState(false);
      var [hostError, setHostError] = React.useState(null);
      var [overlay, setOverlay] = React.useState(null);
      var [editor, setEditor] = React.useState(null);
      var [access, setAccess] = React.useState({ status: 'idle', pending: 0, error: null });
      var [renderCache, setRenderCache] = React.useState({});
      var [pageTextCache, setPageTextCache] = React.useState({});
      var [notice, setNotice] = React.useState('');
      var [pythonUnavailable, setPythonUnavailable] = React.useState(false);
      var hostRef = React.useRef(null);
      var stateRef = React.useRef(null);
      var focusAtRef = React.useRef(Date.now());
      var queueRef = React.useRef([]);
      var flushingRef = React.useRef(false);
      var retryRef = React.useRef(null);
      var mountedRef = React.useRef(true);
      var handlerRef = React.useRef(null);
      var renderCacheRef = React.useRef({});
      var renderInflightRef = React.useRef({});
      var pageTextRef = React.useRef({});
      function applyState(next) {
        stateRef.current = next;
        setReviewState(next);
      }
      function announce(message) {
        setNotice(message);
      }
      function markFocus() {
        focusAtRef.current = Date.now();
      }
      function elapsedSinceFocus() {
        return Math.max(0, Date.now() - focusAtRef.current);
      }
      /* -- data loading ---------------------------------------------------- */
      React.useEffect(function () {
        mountedRef.current = true;
        return function () {
          mountedRef.current = false;
          if (retryRef.current) clearTimeout(retryRef.current);
          queueRef.current = [];
        };
      }, []);
      React.useEffect(function () {
        var alive = true;
        setPhase('loading');
        setHostError(null);
        setPythonUnavailable(false);
        var host = demoRequested ? null : createRpcHost(moduleContext.current ? moduleContext.current.connection : null);
        var mockPackage = null;
        if (!host) {
          mockPackage = mock.buildMockPackage();
          host = createMockHost(mockPackage);
          setMockMode(true);
        } else {
          setMockMode(false);
        }
        hostRef.current = host;
        if (!host.available) {
          Promise.resolve().then(function () {
            if (!alive) return;
            var demoState = state.createReviewState(mockPackage, { now: Date.now() });
            applyState(demoState);
            setPkg(mockPackage);
            setPapers(mock.papers());
            setPhase('ready');
            markFocus();
            announce('Demo package loaded — host unavailable, nothing is persisted.');
          });
          return function () { alive = false; };
        }
        Promise.resolve().then(function () {
          return host.listPapers();
        }).then(function (list) {
          if (!alive) return;
          if (!Array.isArray(list) || !list.length) {
            setPapers([]);
            setPhase('empty');
            return;
          }
          setPapers(list);
          var first = list[0];
          return host.getPackage(first.paperId).then(function (value) {
            if (!alive) return;
            var normalized = normalizePackage(value);
            var nextState = state.createReviewState(normalized, { now: Date.now() });
            setPkg(normalized);
            applyState(nextState);
            setPhase('ready');
            markFocus();
            announce('Review package loaded: ' + normalized.paperId + ' · run ' + normalized.runId);
          });
        }).catch(function (error) {
          if (!alive) return;
          setHostError(messageOf(error));
          setPhase('error');
        });
        return function () { alive = false; };
      }, [reloadKey, demoRequested]);
      /* -- live timer ------------------------------------------------------ */
      React.useEffect(function () {
        if (phase !== 'ready') return undefined;
        var id = setInterval(function () { setNow(Date.now()); }, 1000);
        return function () { clearInterval(id); };
      }, [phase]);
      /* -- page text for page-level evidence (Host document service) -------- */
      React.useEffect(function () {
        if (phase !== 'ready' || !reviewState) return;
        var experiment = reviewState.experiments[reviewState.focus.index];
        if (!experiment) return;
        var outcome = state.primaryOutcome(reviewState, experiment);
        var selection = evidence.selectEvidence(reviewState, evidence.refsForField(experiment, outcome, reviewState.focus.field));
        if (selection.mode !== 'page' || selection.text) return;
        var key = reviewState.paperId + ':' + selection.page;
        if (pageTextRef.current[key]) return;
        pageTextRef.current[key] = { state: 'loading' };
        setPageTextCache(Object.assign({}, pageTextRef.current));
        var host = hostRef.current;
        if (!host) return;
        var sourcePath = selection.anchor && selection.anchor.sourcePath ? selection.anchor.sourcePath : null;
        host.pageText(sourcePath, selection.page, reviewState.paperId).then(function (result) {
          var text = result && typeof result.text === 'string' ? result.text : '';
          pageTextRef.current[key] = text.trim()
            ? { state: 'ready', text: text }
            : { state: 'empty', text: '', page: selection.page };
          setPageTextCache(Object.assign({}, pageTextRef.current));
        }).catch(function (error) {
          var code = error && error.code ? String(error.code) : 'document_unavailable';
          var message = code === 'provider_not_configured'
            ? 'the document text provider is not configured'
            : (code === 'document_unavailable' || code === 'not_found')
              ? 'the Host document service is unavailable for this source'
              : messageOf(error);
          pageTextRef.current[key] = { state: 'error', code: code, error: message };
          setPageTextCache(Object.assign({}, pageTextRef.current));
        });
      }, [reviewState, phase]);
      /* -- queued review-event writes -------------------------------------- */
      var writeAttemptsRef = React.useRef({});
      function enqueue(event) {
        if (!event) return;
        queueRef.current.push(event);
        setAccess({ status: 'saving', pending: queueRef.current.length, error: null, code: null });
        flushQueue();
      }
      function acknowledgedMessage(pendingEntry, ack, label) {
        var target = label ? ' entry ' + label : '';
        var revision = ack && Number.isInteger(ack.revision) && ack.revision > 0 ? ' · revision ' + ack.revision : '';
        if (!pendingEntry) return 'Saved' + revision;
        if (pendingEntry.action === 'confirm') return 'Host confirmed' + target + revision;
        if (pendingEntry.action === 'reject') return 'Host rejected' + target + revision;
        if (pendingEntry.action === 'defer') return 'Host deferred' + target + revision;
        if (pendingEntry.action === 'edit') return 'Host saved the edit' + target + revision;
        if (pendingEntry.action === 'add') return 'Host saved the addition' + revision;
        return 'Saved' + revision;
      }
      function flushQueue() {
        if (flushingRef.current) return;
        var host = hostRef.current;
        if (!host) return;
        flushingRef.current = true;
        function step() {
          if (!queueRef.current.length) {
            flushingRef.current = false;
            if (mountedRef.current) setAccess({ status: 'saved', pending: 0, error: null, code: null, savedAt: Date.now() });
            return;
          }
          var event = queueRef.current[0];
          // The Host fences writes on the latest revision; stamp every attempt
          // with the last acknowledged revision rather than a local guess.
          if (stateRef.current) event = Object.assign({}, event, { reviewRevision: stateRef.current.reviewRevision });
          host.applyEvent(event).then(function (ack) {
            queueRef.current.shift();
            delete writeAttemptsRef.current[event.eventId];
            if (!mountedRef.current) { flushingRef.current = false; return; }
            var pendingEntry = stateRef.current && stateRef.current.pending ? stateRef.current.pending[event.eventId] : null;
            var focused = stateRef.current && stateRef.current.pending ? stateRef.current.experiments : [];
            var label = null;
            if (pendingEntry && pendingEntry.experimentId) {
              for (var i = 0; i < focused.length; i += 1) {
                if (focused[i].experimentId === pendingEntry.experimentId) { label = focused[i].entryLabel; break; }
              }
            }
            if (stateRef.current) {
              var acknowledged = reducers.acceptAck(stateRef.current, ack, event.eventId);
              if (ack && ack.stored === false) acknowledged = Object.assign({}, acknowledged, { simulated: true });
              applyState(acknowledged);
            }
            if (pendingEntry) announce((mockMode ? 'Simulated (demo, not persisted): ' : '') + acknowledgedMessage(pendingEntry, ack, label));
            setAccess({ status: queueRef.current.length ? 'saving' : 'saved', pending: queueRef.current.length, error: null, code: null, savedAt: Date.now() });
            step();
          }).catch(function (error) {
            flushingRef.current = false;
            if (!mountedRef.current) return;
            var failure = classifyWriteFailure(error);
            var code = failure.code === 'transport_error' ? null : failure.code;
            var message = messageOf(error);
            // The Host did not accept this event: undo its optimistic UI. The
            // event stays queued so "Retry save" can re-send it.
            if (stateRef.current) applyState(reducers.rollbackPending(stateRef.current, event.eventId));
            var attempts = (writeAttemptsRef.current[event.eventId] || 0) + 1;
            writeAttemptsRef.current[event.eventId] = attempts;
            var serverRejected = failure.serverRejected;
            setAccess({
              status: serverRejected ? 'error' : 'queued',pending: queueRef.current.length,error: message,code: failure.code,
            });
            announce((serverRejected ? 'Save rejected (' + code + '): ' : 'Save queued (transport): ')
              + message + ' — the entry was reverted; retry is available.');
            if (failure.autoRetry && attempts < 6 && !retryRef.current) {
              retryRef.current = setTimeout(function () {
                retryRef.current = null;
                flushQueue();
              }, 5000);
            }
          });
        }
        step();
      }
      function retryQueue() {
        if (retryRef.current) {
          clearTimeout(retryRef.current);
          retryRef.current = null;
        }
        setAccess({ status: 'queued', pending: queueRef.current.length, error: null, code: null });
        flushQueue();
      }
      function commitResult(result) {
        if (!result || !result.state) return;
        applyState(result.state);
        markFocus();
        enqueue(result.event);
        return result;
      }
      /* -- focus / selection ----------------------------------------------- */
      function focusEntry(index, field) {
        if (!stateRef.current) return;
        var result = reducers.focusEntry(stateRef.current, index, field);
        applyState(result.state);
        markFocus();
      }
      function selectPaper(paperId) {
        var host = hostRef.current;
        if (!host || !paperId) return;
        if (stateRef.current && stateRef.current.paperId === paperId) return;
        if (!host.available) {
          announce('The bundled demo contains only the p05 package.');
          return;
        }
        setPhase('loading');
        host.getPackage(paperId).then(function (value) {
          var normalized = normalizePackage(value);
          var nextState = state.createReviewState(normalized, { now: Date.now() });
          setPkg(normalized);
          applyState(nextState);
          setPhase('ready');
          markFocus();
          announce('Loaded ' + normalized.paperId);
        }).catch(function (error) {
          setHostError(messageOf(error));
          setPhase('error');
        });
      }
      /* -- human actions --------------------------------------------------- */
      function currentExperiment() {
        var currentState = stateRef.current;
        if (!currentState || currentState.focus.index < 0) return null;
        return currentState.experiments[currentState.focus.index] || null;
      }
      function doConfirm() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var experiment = currentExperiment();
        var result = reducers.confirm(currentState, { now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench' });
        if (!result.event) return;
        commitResult(result);
        announce('Confirmation for entry ' + (experiment ? experiment.entryLabel : '') + ' sent — awaiting Host ack');
      }
      function doReject(category) {
        var currentState = stateRef.current;
        if (!currentState) return;
        var experiment = currentExperiment();
        var note = overlay && overlay.note ? String(overlay.note).trim() : '';
        var result = reducers.reject(currentState, {
          now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench',category: category || 'other', note: note || undefined,
        });
        if (!result.event) return;
        commitResult(result);
        setOverlay(null);
        announce('Rejection of entry ' + (experiment ? experiment.entryLabel : '') + ' sent — awaiting Host ack');
      }
      function doDefer() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var experiment = currentExperiment();
        var result = reducers.defer(currentState, { now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench' });
        if (!result.event) return;
        commitResult(result);
        announce('Deferral of entry ' + (experiment ? experiment.entryLabel : '') + ' sent — awaiting Host ack');
      }
      function doNext() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var experiment = currentExperiment();
        var result = reducers.next(currentState, { now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench' });
        if (!result.event) return;
        commitResult(result);
        announce('Advanced past ' + (experiment ? experiment.entryLabel : '') + ' (event queued)');
      }
      function openFocusedEditor() {
        var currentState = stateRef.current;
        if (!currentState || currentState.focus.index < 0) return;
        openEditorFor(currentState.focus.field);
      }
      function openEditorFor(field) {
        var currentState = stateRef.current;
        if (!currentState || currentState.focus.index < 0) {
          announce('No entry focused.');
          return;
        }
        var experiment = currentExperiment();
        var outcome = state.primaryOutcome(currentState, experiment);
        var draft = '';
        if (field === 'yield') {
          var yieldInfo = state.effectiveYield(currentState, experiment);
          draft = yieldInfo.raw || '';
        } else if (field === 'productSmiles') {
          var product = state.effectiveProductSmiles(currentState, experiment);
          draft = product && product.smiles ? product.smiles : '';
        } else if (field === 'solvent') {
          var conditions = state.effectiveConditions(currentState, experiment);
          draft = Array.isArray(conditions.solvent) && conditions.solvent[0] && conditions.solvent[0].name ? conditions.solvent[0].name : '';
        } else if (field === 'equivalents') {
          var conds = state.effectiveConditions(currentState, experiment);
          draft = conds.other && conds.other.reagentsRaw ? conds.other.reagentsRaw : '';
        } else {
          var effective = state.effectiveConditions(currentState, experiment);
          var measured = effective[field];
          draft = measured && measured.raw ? measured.raw : '';
        }
        if (field === 'reactionSmiles') {
          var template = experiment.templateRef ? currentState.index.templatesById[experiment.templateRef] : null;
          draft = template && template.reactionSmiles ? template.reactionSmiles : '';
        }
        var warned = null;
        if (field === 'reactionSmiles') {
          var dependents = currentState.experiments.filter(function (entry) {
            return entry.templateRef === (experiment ? experiment.templateRef : null);
          }).length;
          warned = dependents + ' dependent entries will re-enter review when the template revision bumps.';
        }
        setEditor({
          field: field,draft: draft,validation: null,validating: false,
          error: null,templateWarning: warned,baseValue: draft,
        });
        setOverlay(null);
        markFocus();
      }
      function openTemplateEditor() {
        if (!stateRef.current) return;
        openEditorFor('reactionSmiles');
      }
      function updateEditor(value) {
        setEditor(function (previous) {
          return previous ? Object.assign({}, previous, { draft: value }) : previous;
        });
      }
      function closeEditor() {
        setEditor(null);
      }
      function saveEditor() {
        var currentState = stateRef.current;
        var currentEditor = editor;
        if (!currentState || !currentEditor) return;
        var result;
        if (currentEditor.field === 'reactionSmiles') {
          var experiment = currentExperiment();
          var templateId = experiment && experiment.templateRef
            ? experiment.templateRef
            : (currentState.templates[0] ? currentState.templates[0].templateId : null);
          if (!templateId) { announce('No template to edit.'); return; }
          result = reducers.bumpTemplate(currentState, {
            templateId: templateId,reactionSmiles: currentEditor.draft,now: Date.now(),elapsedMs: elapsedSinceFocus(),
            actorId: 'workbench',
          });
          if (!result.event) return;
          commitResult(result);
          setEditor(null);
          announce('Template revision submitted — ' + result.dependents + ' dependent entries re-enter review after the Host acks');
          return;
        }
        if (currentEditor.field === 'productSmiles') {
          var validation = currentEditor.validation;
          if (!validation || !validation.valid || !validation.canonicalSmiles) {
            setEditor(Object.assign({}, currentEditor, { error: 'Validate the structure through the Host before accepting.' }));
            return;
          }
          result = reducers.editProduct(currentState, {
            smiles: validation.canonicalSmiles,formula: validation.formula,stereo: validation.stereo,now: Date.now(),
            elapsedMs: elapsedSinceFocus(),actorId: 'workbench',
          });
        } else {
          result = reducers.editField(currentState, {
            field: currentEditor.field,raw: currentEditor.draft,now: Date.now(),elapsedMs: elapsedSinceFocus(),
            actorId: 'workbench',
          });
        }
        if (!result.event) return;
        commitResult(result);
        setEditor(null);
        announce('Edit on entry ' + (currentExperiment() ? currentExperiment().entryLabel : '') + ' sent — awaiting Host ack');
      }
      function submitAddExperiment() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var entryLabel = overlay && overlay.entryLabel ? String(overlay.entryLabel).trim() : '';
        var note = overlay && overlay.note ? String(overlay.note).trim() : '';
        var result = reducers.addExperiment(currentState, {
          entryLabel: entryLabel, note: note || undefined,now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench',
        });
        if (!result.event) return;
        commitResult(result);
        setOverlay(null);
        announce('Missed experiment ' + entryLabel + ' sent — awaiting Host ack');
      }
      function submitCompetingOutcome() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var result = reducers.addOutcome(currentState, {
          raw: overlay && overlay.raw ? overlay.raw : '',productName: overlay && overlay.productName ? overlay.productName : undefined,
          now: Date.now(), elapsedMs: elapsedSinceFocus(), actorId: 'workbench',
        });
        if (!result.event) return;
        commitResult(result);
        setOverlay(null);
        announce('Competing outcome sent — awaiting Host ack');
      }
      function setOverlayNote(note) {
        setOverlay(function (previous) { return previous ? Object.assign({}, previous, { note: note }) : previous; });
      }
      function setOverlayField(field, value) {
        setOverlay(function (previous) { return previous ? Object.assign({}, previous, { [field]: value }) : previous; });
      }
      function retryLoad() {
        setDemoRequested(false);
        setReloadKey(function (value) { return value + 1; });
      }
      function loadDemo() {
        setDemoRequested(true);
        setReloadKey(function (value) { return value + 1; });
      }
      /* -- export ---------------------------------------------------------- */
      function doExport() {
        var currentState = stateRef.current;
        var host = hostRef.current;
        if (!currentState || !host) return;
        var stats = vrph.computeStats(currentState, Date.now());
        var payload = {
          paperId: currentState.paperId,runId: currentState.runId,revision: currentState.reviewRevision,format: 'review-package',
          machineRevision: currentState.revision,exportFormat: 'chemdata-review-run/0.1',exportedAt: new Date().toISOString(),stats: stats,
          reviewPackage: pkg,reviewSession: {
            statuses: currentState.statuses,fieldEdits: currentState.fieldEdits,events: currentState.events,
          },
        };
        host.exportRun(payload).then(function (result) {
          if (result && typeof result.content === 'string') {
            downloadExport(result, payload);
            announce('Exported ' + (result.filename || 'review run'));
            return;
          }
          var target = result && (result.outDir || result.dir || result.manifestPath || result.path);
          announce('Host exported ' + payload.paperId + ' r' + payload.revision + ' as review-package' + (target ? ' → ' + target : '') + '.');
        }).catch(function (error) {
          downloadExport(null, payload);
          announce('Host export unavailable (' + messageOf(error) + ') — downloaded the local review state instead.');
        });
      }
      function downloadExport(result, payload) {
        var content = result && typeof result.content === 'string' ? result.content : JSON.stringify(payload, null, 2);
        var filename = (result && result.filename) || ('chemdata-' + (payload.paperId || 'paper') + '-review.json');
        var mimeType = (result && result.mimeType) || 'application/json';
        try {
          if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof Blob === 'undefined') {
            announce('Export requires a browser document; nothing was downloaded.');
            return;
          }
          var blob = new Blob([content], { type: mimeType });
          var url = URL.createObjectURL(blob);
          var anchor = document.createElement('a');
          anchor.href = url;
          anchor.download = filename;
          anchor.rel = 'noopener';
          anchor.click();
          setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
        } catch (error) {
          announce('Export blocked by the environment: ' + messageOf(error));
        }
      }
      /* -- template rendering (SVG cache + loading/error) ------------------ */
      function ensureStructureRender() {
        var currentState = stateRef.current;
        if (!currentState) return;
        var experiment = currentExperiment();
        var template = experiment && experiment.templateRef ? currentState.index.templatesById[experiment.templateRef] : null;
        var smiles = template && template.reactionSmiles ? template.reactionSmiles : null;
        if (!smiles) return;
        if (renderCacheRef.current[smiles] || renderInflightRef.current[smiles]) return;
        var host = hostRef.current;
        if (!host) return;
        renderInflightRef.current[smiles] = true;
        renderCacheRef.current[smiles] = { status: 'loading' };
        setRenderCache(Object.assign({}, renderCacheRef.current));
        host.renderTemplate(smiles).then(function (result) {
          renderInflightRef.current[smiles] = false;
          renderCacheRef.current[smiles] = { status: 'ready', svg: result.svg || null, dataUrl: result.dataUrl || null };
          setRenderCache(Object.assign({}, renderCacheRef.current));
        }).catch(function (error) {
          renderInflightRef.current[smiles] = false;
          renderCacheRef.current[smiles] = { status: 'error', error: messageOf(error) };
          setRenderCache(Object.assign({}, renderCacheRef.current));
          var message = messageOf(error).toLowerCase();
          if (message.indexOf('python') !== -1 || message.indexOf('rdkit') !== -1 || message.indexOf('renderer unavailable') !== -1) {
            setPythonUnavailable(true);
          }
        });
      }
      React.useEffect(function () {
        ensureStructureRender();
      });
      /* -- structure validation (debounced, Host chemistry service) -------- */
      React.useEffect(function () {
        if (!editor) return undefined;
        if (editor.field !== 'productSmiles' && editor.field !== 'reactionSmiles') return undefined;
        var text = String(editor.draft || '').trim();
        if (!text) {
          setEditor(function (previous) {
            return previous ? Object.assign({}, previous, { validation: null, validating: false, error: null }) : previous;
          });
          return undefined;
        }
        var host = hostRef.current;
        if (!host) return undefined;
        var cancelled = false;
        setEditor(function (previous) {
          return previous ? Object.assign({}, previous, { validating: true, error: null }) : previous;
        });
        var timer = setTimeout(function () {
          host.validateChem(text).then(function (result) {
            if (cancelled) return;
            setEditor(function (previous) {
              return previous ? Object.assign({}, previous, { validation: result, validating: false, error: null }) : previous;
            });
          }).catch(function (error) {
            if (cancelled) return;
            setEditor(function (previous) {
              return previous ? Object.assign({}, previous, { validation: null, validating: false, error: messageOf(error) }) : previous;
            });
            var message = messageOf(error).toLowerCase();
            if (message.indexOf('python') !== -1 || message.indexOf('rdkit') !== -1) setPythonUnavailable(true);
          });
        }, 400);
        return function () {
          cancelled = true;
          clearTimeout(timer);
        };
      }, [editor ? editor.field : null, editor ? editor.draft : null]);
      /* -- keyboard -------------------------------------------------------- */
      handlerRef.current = function (event) {
        var resolved = keymap.resolveKey({
          key: event.key,target: event.target,overlay: overlay ? overlay.kind : null,ctrlKey: event.ctrlKey,
          metaKey: event.metaKey,altKey: event.altKey,
        });
        if (!resolved) return;
        event.preventDefault();
        switch (resolved.type) {
          case 'escape':
            if (overlay) setOverlay(null);
            if (editor) setEditor(null);
            break;
          case 'help':
            setOverlay({ kind: 'help' });
            break;
          case 'confirm':
            doConfirm();
            break;
          case 'edit':
            openFocusedEditor();
            break;
          case 'reject':
            setOverlay({ kind: 'reject', note: '', category: null });
            break;
          case 'defer':
            doDefer();
            break;
          case 'next':
            doNext();
            break;
          case 'add':
            setOverlay({ kind: 'add', entryLabel: '', note: '' });
            break;
          case 'next-entry':
            if (stateRef.current) focusEntry(stateRef.current.focus.index + 1, stateRef.current.focus.field);
            break;
          case 'prev-entry':
            if (stateRef.current) focusEntry(stateRef.current.focus.index - 1, stateRef.current.focus.field);
            break;
          case 'reject-category':
            doReject(ERROR_CATEGORIES[resolved.index] || 'other');
            break;
          default:
            break;
        }
      };
      React.useEffect(function () {
        if (phase !== 'ready') return undefined;
        function onKeyDown(event) {
          if (handlerRef.current) handlerRef.current(event);
        }
        window.addEventListener('keydown', onKeyDown);
        return function () { window.removeEventListener('keydown', onKeyDown); };
      }, [phase]);
      /* -- actions + render ------------------------------------------------ */
      var actions = {
        focusEntry: focusEntry,selectPaper: selectPaper,retryLoad: retryLoad,loadDemo: loadDemo,
        retryQueue: retryQueue,openProvenance: function () { setOverlay({ kind: 'provenance' }); },openSource: function () { setOverlay({ kind: 'source' }); },
        doExport: doExport,doConfirm: doConfirm,openFocusedEditor: openFocusedEditor,
        openReject: function () { setOverlay({ kind: 'reject', note: '', category: null }); },doDefer: doDefer,doNext: doNext,
        openAdd: function () { setOverlay({ kind: 'add', entryLabel: '', note: '' }); },openHelp: function () { setOverlay({ kind: 'help' }); },
        openTemplateEditor: openTemplateEditor,openProductEditor: function () { openEditorFor('productSmiles'); },
        openCompeting: function () { setOverlay({ kind: 'competing', productName: '', raw: '' }); },
        openCompeting: function () { setOverlay({ kind: 'competing', productName: '', raw: '' }); },closeOverlay: function () { setOverlay(null); },
        closeEditor: closeEditor,updateEditor: updateEditor,saveEditor: saveEditor,rejectWith: doReject,
        setOverlayNote: setOverlayNote,setOverlayField: setOverlayField,submitAddExperiment: submitAddExperiment,submitCompetingOutcome: submitCompetingOutcome,
      };
      var model = createViewModel({
        phase: phase,papers: papers,pkg: pkg,state: reviewState,
        now: now,mock: mockMode,hostError: hostError,notice: notice,
        access: access,editor: editor,overlay: overlay,renderCache: renderCache,
        pageTextCache: pageTextCache,pythonUnavailable: pythonUnavailable,
        sourceMissing: phase === 'ready' ? isSourceMissing(pkg, papers.filter(function (paper) { return paper.paperId === (pkg && pkg.paperId); })[0]) : false,
      });
      return renderApp(model, actions);
    }
    /* =========================================================================
     * SECTION 13 — sidebar icon + plugin registration + hooks
     * ========================================================================= */
    function SidebarIcon() {
      return h('svg', {
        viewBox: '0 0 16 16',width: 16,height: 16,fill: 'none',
        stroke: 'currentColor',strokeWidth: 1.3,strokeLinecap: 'round',strokeLinejoin: 'round',
        'aria-hidden': 'true',focusable: 'false',
      },h('path', { d: 'M6.2 1.8h3.6M7 1.8v3.1L3.4 11.1a1.6 1.6 0 0 0 1.4 2.4h6.4a1.6 1.6 0 0 0 1.4-2.4L9 4.9V1.8' }),h('path', { d: 'M4.9 9.4h6.2M6.2 12.1h3.6' }));
    }
    var internals = {
      format: format,evidence: evidence,grouping: grouping,vrph: vrph,
      reducers: reducers,keymap: keymap,mock: Object.assign({}, mock, { createMockHost: createMockHost }),state: state,
      render: {
        createViewModel: createViewModel,renderApp: renderApp,makeNoopActions: makeNoopActions,tableLabel: tableLabel,
        isSourceMissing: isSourceMissing,
      },host: { createRpcHost: createRpcHost, normalizePaperList: normalizePaperList, normalizeChemResult: normalizeChemResult },
      queue: { classifyWriteFailure: classifyWriteFailure },css: WORKBENCH_CSS,endpoints: RPC_ENDPOINTS,
    };
    /* ------------------------------------------------------------------------
     * V0.2.0 workbench entry (opt-in, explicit, reversible).
     *
     * The default `main` panel below is the V1 workbench and stays the default
     * until the V0.2.0 sidebar has passed its Windows DSH acceptance. Switching
     * is an explicit host-side flag — never automatic:
     *
     *   window.__CHEMEX_WORKBENCH__ = 'v2'                       (or)
     *   localStorage.setItem('chemdata.workbench', 'v2')
     *
     * and the workbench URL (served by `chemex_local serve`, default :8765) is
     *   window.__CHEMEX_V2_URL__ / localStorage['chemdata.v2url'].
     *
     * Clearing the flag (or the panel's own "Back to V1" button) returns to V1
     * on the next mount; nothing of V1 is removed or altered by the switch.
     * --------------------------------------------------------------------- */
    var V2_FLAG = 'chemdata.workbench';
    var V2_URL_KEY = 'chemdata.v2url';
    var V2_DEFAULT_URL = 'http://127.0.0.1:8765/';
    function readFlag(key) {
      try { return window.localStorage.getItem(key); } catch (_err) { return null; }
    }
    function v2Requested() {
      if (typeof window === 'undefined') return false;
      return window.__CHEMEX_WORKBENCH__ === 'v2' || readFlag(V2_FLAG) === 'v2';
    }
    function v2Url() {
      return (typeof window !== 'undefined' && (window.__CHEMEX_V2_URL__ || readFlag(V2_URL_KEY))) || V2_DEFAULT_URL;
    }
    function exitV2() {
      try { window.localStorage.removeItem(V2_FLAG); } catch (_err) { /* storage unavailable */ }
      window.__CHEMEX_WORKBENCH__ = 'v1';
      window.location.reload();
    }
    function V2Workbench() {
      return h('div', { className: 'cdw-v2-host', style: { display: 'flex', flexDirection: 'column', height: '100%', minHeight: '0' } },
        h('div', { className: 'cdw-v2-bar', style: { display: 'flex', gap: '8px', alignItems: 'center', padding: '4px 8px', fontSize: '12px' } },
          h('span', null, 'ChemEx v0.2.0 workbench (V0.2.0 sidebar preview)'),
          h('button', { type: 'button', className: 'cdw-btn', onClick: exitV2 }, 'Back to V1 workbench')
        ),
        h('iframe', {
          title: 'ChemEx v0.2.0 review workbench',
          src: v2Url(),
          style: { flex: '1 1 auto', width: '100%', border: '0', minHeight: '0' },
        })
      );
    }
    if (typeof globalThis !== 'undefined' && typeof globalThis.__CHEMDATA_TEST_HOOK__ === 'function') {
      globalThis.__CHEMDATA_TEST_HOOK__(internals);
    }
    return {
      inject: ['slots', 'connection'],apply: function (ctx) {
        moduleContext.current = ctx;
        ctx.slots.inject('main', function () {
          // Explicit, reversible switch to the V0.2.0 workbench; V1 stays the default.
          if (v2Requested()) {
            return ctx.slots.register({ name: 'main', key: PANEL_ID + '-v2' }, V2Workbench);
          }
          return ctx.slots.register({ name: 'main', key: PANEL_ID }, Workbench);
        });
        ctx.slots.inject('sidebar.panellist', function () {
          return ctx.slots.register({ name: 'sidebar.panellist', id: PANEL_ID, order: 100, label: PANEL_LABEL },SidebarIcon);
        });
      },
    };
  },
});