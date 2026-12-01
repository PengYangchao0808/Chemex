/**
 * Register the bundled `chemdata` Skill with the host skill registry.
 *
 * The skill body is read lazily from the installed package
 * (`<package>/skills/chemdata/SKILL.md`) and its references stay progressive
 * through `resourceBase`. A missing skill bundle raises a precise error naming
 * the path; the plugin entry catches it, logs it, and keeps the tools working.
 */

import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { fail } from './schema.js'

export const SKILL_DIR = fileURLToPath(new URL('../skills/chemdata/', import.meta.url))
export const SKILL_PATH = join(SKILL_DIR, 'SKILL.md')

export const SKILL_DESCRIPTION =
  'ChemData literature extraction: read papers/workbooks, normalize conditions and yields, verify structures with RDKit, and emit a frozen ReviewPackage; human confirmation happens only in the Review Workbench.'

export const SKILL_WHEN_TO_USE =
  'When a task needs chemistry-aware extraction or normalization into a ChemData ReviewPackage, or a review of an existing package.'

/**
 * @param {{ctx: object, logger?: object}} options
 * @returns {Promise<() => void>} the skill disposer
 */
export async function registerChemdataSkill({ ctx }) {
  const skills = typeof ctx.get === 'function' ? ctx.get('skills') : ctx.skills
  if (!skills) {
    throw fail('skills_unavailable', 'the host skill registry is not available; the chemdata skill cannot be registered', {
      injection: 'skills',
    })
  }
  if (!existsSync(SKILL_PATH)) {
    throw fail('skill_bundle_missing', `chemdata skill bundle is missing: ${SKILL_PATH}`, {
      path: SKILL_PATH,
      dir: SKILL_DIR,
    })
  }
  const content = await readFile(SKILL_PATH, 'utf8')
  return skills.register({
    name: 'chemdata',
    description: SKILL_DESCRIPTION,
    whenToUse: SKILL_WHEN_TO_USE,
    content,
    source: 'bundled',
    path: SKILL_PATH,
    resourceBase: { kind: 'directory', path: SKILL_DIR },
  })
}
