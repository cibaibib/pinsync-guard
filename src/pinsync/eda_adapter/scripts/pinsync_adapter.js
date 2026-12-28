// Fixed, whitelisted adapter script for lceda-pro CLI (`lceda-pro invoke --code-file`).
// Executed in the editor command space as an async function body; reads args via `__CLI__.args`.
// NEVER use eval() or dynamically concatenate LLM-generated JavaScript.

const cliArgs = typeof __CLI__ !== "undefined" && __CLI__.args ? __CLI__.args : {};
const action = cliArgs.action;
const payload = cliArgs.payload || {};

async function ensurePcbOpen() {
  for (let i = 0; i < 15; i++) {
    const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
    if (Array.isArray(pcbs) && pcbs.length > 0) {
      await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
      await new Promise((r) => setTimeout(r, 1000));
      return pcbs[0];
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error("PCB_NOT_READY: No PCB document found after waiting");
}

async function ensureSchematicOpen() {
  for (let i = 0; i < 15; i++) {
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
    if (Array.isArray(pages) && pages.length > 0) {
      await eda.dmt_EditorControl.openDocument(pages[0].uuid);
      await new Promise((r) => setTimeout(r, 1000));
      return pages[0];
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error("SCHEMATIC_NOT_READY: No schematic page found after waiting");
}

async function handleReadBoardState() {
  await ensurePcbOpen();
  const pcbComponents = await eda.pcb_PrimitiveComponent.getAll();
  const pcbNets = await eda.pcb_Net.getAllNets();

  const components = {};
  for (const comp of pcbComponents || []) {
    const designator = comp.getState_Designator ? comp.getState_Designator() : null;
    if (!designator) continue;

    const primitiveId = comp.getState_PrimitiveId ? comp.getState_PrimitiveId() : null;
    const name = comp.getState_Name ? comp.getState_Name() : "";
    const footprint = comp.getState_Footprint ? comp.getState_Footprint() : "";
    const otherProperty = comp.getState_OtherProperty ? comp.getState_OtherProperty() || {} : {};
    const layer = comp.getState_Layer ? comp.getState_Layer() : null;

    const compNets = [];
    if (typeof eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId === "function" && primitiveId) {
      const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(primitiveId);
      for (const pin of pins || []) {
        const netName = pin.getState_Net ? pin.getState_Net() : null;
        if (netName && !compNets.includes(netName)) {
          compNets.push(netName);
        }
      }
    }

    components[designator] = {
      primitiveId,
      designator,
      name,
      footprint,
      layer,
      otherProperty,
      nets: compNets,
    };
  }

  const nets = {};
  for (const netInfo of pcbNets || []) {
    if (netInfo && netInfo.net) {
      nets[netInfo.net] = {
        length: netInfo.length ?? 0,
        color: netInfo.color ?? null,
      };
    }
  }

  return {
    mode: "lceda",
    components,
    nets,
    pin_map: {},
  };
}

async function handleApplyActions() {
  await ensurePcbOpen();
  const actions = Array.isArray(payload.actions) ? payload.actions : [];
  const pcbComponents = await eda.pcb_PrimitiveComponent.getAll();
  const byDesignator = {};
  for (const comp of pcbComponents || []) {
    const des = comp.getState_Designator ? comp.getState_Designator() : null;
    if (des) byDesignator[des] = comp;
  }

  const changes = [];
  for (const item of actions) {
    const targetRef = item.target_ref;
    const comp = byDesignator[targetRef];
    if (!comp) {
      throw new Error(`COMPONENT_NOT_FOUND: ${targetRef}`);
    }
    const primitiveId = comp.getState_PrimitiveId();
    const field = String(item.field || "").toLowerCase();
    let updateProps = {};
    let beforeVal = null;

    if (field === "value" || field === "name") {
      beforeVal = comp.getState_Name ? comp.getState_Name() : null;
      updateProps = { name: item.new_value };
    } else if (field === "designator") {
      beforeVal = comp.getState_Designator ? comp.getState_Designator() : null;
      updateProps = { designator: item.new_value };
    } else if (field === "silkcolor" || field === "silkscreen") {
      updateProps = { silkColor: item.new_value };
    } else if (field === "note" || field === "otherproperty") {
      const existingOther = comp.getState_OtherProperty ? comp.getState_OtherProperty() || {} : {};
      beforeVal = existingOther.note ?? null;
      updateProps = { otherProperty: { ...existingOther, note: item.new_value } };
    } else if (field === "footprint" || field === "package") {
      throw new Error(
        `FOOTPRINT_MODIFY_UNSUPPORTED: IPCB_PrimitiveComponentModifyOptions does not support direct footprint replacement for '${targetRef}'.`
      );
    } else {
      throw new Error(`UNSUPPORTED_FIELD: ${item.field}`);
    }

    await eda.pcb_PrimitiveComponent.modify(primitiveId, updateProps);
    changes.push({
      action_type: item.action_type,
      target_ref: targetRef,
      field: item.field,
      before: beforeVal,
      after: item.new_value,
    });
  }

  const pcbSaved = await eda.pcb_Document.save();
  return {
    mode: "lceda",
    applied_count: changes.length,
    pcb_saved: Boolean(pcbSaved),
    changes,
  };
}

async function handleRunDrcAndExport() {
  await ensureSchematicOpen();
  const schDrcPassed = await eda.sch_Drc.check(true, false, false);
  await ensurePcbOpen();
  const pcbDrcPassed = await eda.pcb_Drc.check(true, false, false);

  const bomFile = await eda.pcb_ManufactureData.getBomFile("pinsync_bom", "csv");
  const netlistFile = await eda.pcb_ManufactureData.getNetlistFile("pinsync_netlist");

  return {
    mode: "lceda",
    sch_drc_passed: Boolean(schDrcPassed),
    pcb_drc_passed: Boolean(pcbDrcPassed),
    drc_passed: Boolean(schDrcPassed) && Boolean(pcbDrcPassed),
    exports: {
      bom_generated: Boolean(bomFile),
      netlist_generated: Boolean(netlistFile),
    },
  };
}

switch (action) {
  case "read_board_state":
    return await handleReadBoardState();
  case "apply_actions":
    return await handleApplyActions();
  case "run_drc_and_export":
    return await handleRunDrcAndExport();
  default:
    throw new Error(`UNSUPPORTED_ACTION: ${String(action)}`);
}
