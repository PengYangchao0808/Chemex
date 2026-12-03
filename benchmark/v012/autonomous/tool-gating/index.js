import { mkdir, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'

// Independent V0.1.2 benchmark-only runtime probe/gate.  It never edits a profile.
export const inject = ['tools']

export async function apply(ctx, config = {}) {
  ctx.on('agent/created', async ({ agent }) => {
    const before = agent.ctx.tools.definitions(agent).map(definition => definition.name)
    const chemdataBefore = before.filter(name => name.startsWith('chemdata_')).sort()
    let restrictionError = null
    if (config.denyChemdata === true && chemdataBefore.length > 0) {
      try {
        agent.ctx.tools.restrict({ deny: chemdataBefore })
      } catch (error) {
        restrictionError = `${error?.name || 'Error'}: ${error?.message || error}`
      }
    }
    const after = agent.ctx.tools.definitions(agent).map(definition => definition.name)
    const skills = agent.ctx.get('skills')
    let skillNames = []
    let skillObservationError = null
    if (skills) {
      try {
        skillNames = (await skills.list({ scope: agent })).map(skill => skill.name).sort()
      } catch (error) {
        skillObservationError = `${error?.name || 'Error'}: ${error?.message || error}`
      }
    }
    const record = {
      schemaVersion: 'chemex-v012-runtime-gating-audit/1.0.0',
      observedAt: new Date().toISOString(),
      profile: process.env.DSH_PROFILE || null,
      arm: config.arm || 'unknown',
      denyChemdataRequested: config.denyChemdata === true,
      restrictionError,
      before: { toolNames: before.sort(), chemdataTools: chemdataBefore },
      after: {
        toolNames: after.sort(),
        chemdataTools: after.filter(name => name.startsWith('chemdata_')).sort(),
        generalPwshVisible: after.includes('pwsh'),
        skillToolVisible: after.includes('skill'),
      },
      skills: {
        servicePresent: Boolean(skills),
        names: skillNames,
        chemdataVisible: skillNames.includes('chemdata'),
        observationError: skillObservationError,
      },
    }
    record.checks = {
      chemdataToolsAbsent: record.after.chemdataTools.length === 0,
      chemdataToolsPresent: record.after.chemdataTools.length > 0,
      chemdataSkillAbsent: !record.skills.chemdataVisible,
      chemdataSkillPresent: record.skills.chemdataVisible,
      generalToolsRetained: record.after.generalPwshVisible,
    }
    if (config.auditPath) {
      const target = resolve(process.cwd(), config.auditPath)
      await mkdir(dirname(target), { recursive: true })
      await writeFile(target, JSON.stringify(record, null, 2) + '\n', 'utf8')
    }
  })
}

export default { inject, apply }
