  // ---- V0.1.5 real-literature tools: corpus registry, name parsing, deterministic
  // reconstruction and evidence verification.  All four wrap bundled Python scripts and
  // return the standard envelope; none of them decides chemistry on its own.
  tools.push({
    name: 'chemdata_reconstruct',
    description:
      'Deterministic Markush/R-group reaction reconstruction: assemble concrete reactants/products from a template plus a substituent map (batch supported), check a hand-written assembly against the tool output, or reverse-derive substituents from a concrete reaction.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: RECONSTRUCT_COMMANDS, description: 'Reconstruction operation.' },
        template: { type: 'string', description: 'Template JSON: {"reactants":["SMILES"],"products":["SMILES"]} with [*:1]-style dummies.' },
        substituents: { type: 'string', description: 'JSON object mapping dummy labels to fragment SMILES, e.g. {"1":"[*]c1ccccc1","2":"H"}.' },
        cases: { type: 'string', description: 'JSON list for assemble-batch: [{"id","template","substituents"}].' },
        concrete: { type: 'string', description: 'Concrete reaction JSON (check / derive).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--template', args.template)
      pushFlag(argv, '--substituents', args.substituents)
      pushFlag(argv, '--cases', args.cases)
      pushFlag(argv, '--concrete', args.concrete)
      return fromPython(await python.run('reconstruct.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_registry',
    description:
      'Per-workspace chemical entity registry: record compounds and reactions while scanning a paper, look structures up by label or SMILES, and detect label/structure conflicts instead of silently re-reading them.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: REGISTRY_COMMANDS, description: 'Registry operation.' },
        path: { type: 'string', description: 'Registry JSON file in the workspace, e.g. registry.json.' },
        label: { type: 'string', description: 'Printed compound or example label, e.g. 3a.' },
        smiles: { type: 'string', description: 'Structure SMILES for add-compound / lookup.' },
        name: { type: 'string', description: 'Chemical name as printed.' },
        page: { type: 'integer', minimum: 1, description: '1-based source page.' },
        bbox: { type: 'string', description: 'Optional source bbox "x0,y0,x1,y1".' },
        source: { type: 'string', description: 'figure|scheme|text|name (where the structure was read).' },
        evidence: { type: 'string', description: 'Verbatim evidence text for this record.' },
        reactants: { type: 'string', description: 'JSON list for add-reaction, e.g. [{"smiles":"...","label":"1a"}].' },
        products: { type: 'string', description: 'JSON list for add-reaction.' },
        conditions: { type: 'string', description: 'JSON list of conditions for add-reaction.' },
        reactionId: { type: 'string', description: 'Optional explicit reaction id.' },
      },
      required: ['command', 'path'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--path', args.path)
      pushFlag(argv, '--label', args.label)
      pushFlag(argv, '--smiles', args.smiles)
      pushFlag(argv, '--name', args.name)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--source', args.source)
      pushFlag(argv, '--evidence', args.evidence)
      pushFlag(argv, '--reactants', args.reactants)
      pushFlag(argv, '--products', args.products)
      pushFlag(argv, '--conditions', args.conditions)
      pushFlag(argv, '--reaction-id', args.reactionId)
      return fromPython(await python.run('registry.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_name2structure',
    description:
      'Resolve an IUPAC/chemical name to a structure with the bundled OPSIN parser (batch supported) and compare it with a SMILES candidate, reporting connectivity and stereo differences separately.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: NAME_COMMANDS, description: 'Name resolution operation.' },
        name: { type: 'string', description: 'One chemical name (resolve / compare).' },
        names: { type: 'string', description: 'JSON list of names or [{"id","name"}] for batch.' },
        namesFile: { type: 'string', description: 'Path to a JSON names file for batch.' },
        smiles: { type: 'string', description: 'Candidate SMILES for compare.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--name', args.name)
      pushFlag(argv, '--names', args.names)
      pushFlag(argv, '--names-file', args.namesFile)
      pushFlag(argv, '--smiles', args.smiles)
      return fromPython(await python.run('name2structure.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_evidence',
    description:
      'Verify that a quoted evidence fragment really occurs on a cited PDF page (text-layer substring, with a fuzzy ratio and best snippet when it does not), persist evidence records, and audit their support rate.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: EVIDENCE_COMMANDS, description: 'Evidence operation.' },
        pdf: { type: 'string', description: 'Path to the source PDF.' },
        page: { type: 'integer', minimum: 1, description: '1-based page number.' },
        quote: { type: 'string', description: 'Verbatim quoted text to verify.' },
        path: { type: 'string', description: 'Evidence JSON file in the workspace (record/list/audit).' },
        kind: { type: 'string', description: 'reaction|condition|structure|yield.' },
        id: { type: 'string', description: 'Optional record id the evidence supports.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--pdf', args.pdf)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--quote', args.quote)
      pushFlag(argv, '--path', args.path)
      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--id', args.id)
      return fromPython(await python.run('evidence.py', argv, { signal: exec?.signal }))
    }),
  })

