import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'

// V0.1.3 benchmark-only runtime probe/gate. It never edits a profile.
//
// It records two independent kinds of evidence:
//   1. At `agent/created`: the tool names and skill names the agent actually sees, before and after
//      the optional ChemData tool restriction.  This is the first-class isolation proof (the same
//      `tools.definitions()` the model-facing schema is assembled from).
//   2. For every dispatch through the tool registry: one line in a JSONL call ledger via the
//      `tools/result` emit event.  That is the "was the tool actually called" proof, independent of
//      the NDJSON console stream.
//
// A probe must never break a run: every write is guarded, and observation failures are recorded in
// the audit document instead of thrown.

export const inject = ['tools']

const CHEM = 'chemdata_'

function utcNow() {
  return new Date().toISOString()
}

function ensure(path) {
  mkdirSync(dirname(path), { recursive: true })
}

export async function apply(ctx, config = {}) {
  const arm = config.arm || 'unknown'
  const auditTarget = config.auditPath ? resolve(process.cwd(), config.auditPath) : null
  const callsTarget = config.callsPath ? resolve(process.cwd(), config.callsPath) : null

  if (callsTarget) {
    ensure(callsTarget)
    ctx.on('tools/result', (exec, result) => {
      try {
        const tool =
          (exec && exec.name) ||
          (exec && exec.tool && exec.tool.name) ||
          (exec && exec.definition && exec.definition.name) ||
          null
        const isError = Boolean(result && (result.isError === true || result.error))
        appendFileSync(
          callsTarget,
          JSON.stringify({ observedAt: utcNow(), arm, tool, agentScoped: Boolean(exec && exec.agent), isError }) + '\n',
          'utf8',
        )
      } catch {
        // Evidence collection is best-effort; it must not alter execution.
      }
    })
  }

  ctx.on('agent/created', async ({ agent }) => {
    const record = {
      schemaVersion: 'chemex-v013-runtime-gating-audit/1.0.0',
      observedAt: utcNow(),
      arm,
      denyChemdataRequested: config.denyChemdata === true,
      profileEnv: process.env.DSH_PROFILE || null,
      processCwd: process.cwd(),
      restrictionError: null,
      before: null,
      after: null,
      skills: null,
      checks: null,
    }
    try {
      const before = agent.ctx.tools.definitions(agent).map(definition => definition.name)
      const chemdataBefore = before.filter(name => name.startsWith(CHEM)).sort()
      if (config.denyChemdata === true && chemdataBefore.length > 0) {
        try {
          agent.ctx.tools.restrict({ deny: chemdataBefore })
        } catch (error) {
          record.restrictionError = `${error?.name || 'Error'}: ${error?.message || error}`
        }
      }
      const after = agent.ctx.tools.definitions(agent).map(definition => definition.name)
      record.before = {
        toolNames: before.slice().sort(),
        chemdataTools: chemdataBefore,
      }
      record.after = {
        toolNames: after.slice().sort(),
        chemdataTools: after.filter(name => name.startsWith(CHEM)).sort(),
        generalPwshVisible: after.includes('pwsh'),
        skillToolVisible: after.includes('skill'),
      }

      const skills = agent.ctx.get('skills')
      record.skills = { servicePresent: Boolean(skills), names: [], chemdataVisible: false, observationError: null }
      if (skills) {
        try {
          const names = (await skills.list({ scope: agent })).map(skill => skill.name)
          record.skills.names = names.slice().sort()
          record.skills.chemdataVisible = record.skills.names.includes('chemdata')
        } catch (error) {
          record.skills.observationError = `${error?.name || 'Error'}: ${error?.message || error}`
        }
      }

      record.checks = {
        chemdataToolsAbsent: record.after.chemdataTools.length === 0,
        chemdataToolsPresent: record.after.chemdataTools.length > 0,
        chemdataSkillAbsent: !record.skills.chemdataVisible,
        chemdataSkillPresent: record.skills.chemdataVisible,
        generalToolsRetained: record.after.generalPwshVisible,
        skillToolAbsent: !record.after.skillToolVisible,
        skillToolPresent: record.after.skillToolVisible,
        restrictionApplied: record.restrictionError === null && record.before.chemdataTools.length === 0
          ? false
          : record.after.chemdataTools.length === 0,
      }
    } catch (error) {
      record.fatalError = `${error?.name || 'Error'}: ${error?.message || error}`
    }
    if (auditTarget) {
      try {
        ensure(auditTarget)
        writeFileSync(auditTarget, JSON.stringify(record, null, 2) + '\n', 'utf8')
      } catch (error) {
        // Nothing else to do: the run continues and the failure stays visible on stderr of the host.
        process.stderr.write(`v013 gating audit write failed: ${error?.message || error}\n`)
      }
    }
  })
}

export default { inject, apply }
