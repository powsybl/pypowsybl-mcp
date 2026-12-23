# Undoing or retiring equipment

`remove_network_elements(element_ids=[...])` deletes elements of any type, and
picks the right removal from the type it finds in the network:

* A **feeder** (load, generator, line, transformer, shunt, SVC, converter
  station) goes **with its bay**, so no orphan breakers or disconnectors are
  left behind.
* An **HVDC line** goes with its converter stations.
* A **voltage level** or a **substation** takes down everything it contains, and
  for a voltage level the far end of its lines and transformers as well. Both
  are refused unless `cascade=True`; the refusal lists what would go -- the
  equipment inside, and by id what lies beyond it: branches, HVDC links with
  their far-end converter station, tie lines -- so ask first, then confirm.
  A voltage level left with no equipment (only its own buses or busbar
  sections) is removed without `cascade`.
* A **switch, bus or busbar section** is removed as is -- prefer removing the
  equipment itself, since deleting topology can disconnect things silently.
* An element named by a **voltage angle limit** (one loaded with the network) is
  never removed or replaced by a topology operation, nor a voltage level or
  substation holding one, even with `cascade=True`: pypowsybl cannot remove the
  limit, and every AC load flow would then fail. Say so; the network has to be
  reloaded without the limit.

Ids of different types can be mixed in one call, in any order. This is not the
same as `set_line_status(line_id, False)`, which only *opens* a branch: an open
branch still exists and is still seen by a security analysis. Use
`set_line_status` for an N-1 study, removal for a structural change. Removal is
**not undoable** in the session; reload the file (or `duplicate_session()`
beforehand) to get the original back -- `clone_variant()` is not enough, it
isolates the state of the network, not its structure.

**Limits, tap changers and reactive limits cannot be removed on their own.**
They have no id of their own: `remove_network_elements` on the line,
transformer or generator they belong to removes that whole element. To change
them, create them again -- that replaces them. When the user asks to remove one,
say it cannot be done, and offer to replace it, or to remove and recreate the
element if that is what they want.
