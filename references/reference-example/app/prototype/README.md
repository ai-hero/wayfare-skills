prototype: tool-library@2

# Prototype

The lending app's design, clickable. People try the catalog and the returns desk
here before any real code is written, so a missing state or a wrong attribute
turns up while it costs a minute to fix. A build of version N is done when the
app matches this prototype at `?v=N`.

## Shape

- **Built from the design system.** Screens are composed from composites
  (`flows/components/`), and composites only from the registry's blocks and
  primitives. The registry parts are installed into the prototype by the
  registry's CLI, at a pinned release, and never edited. They are the
  prototype's own copies, never the app's.
- **SQLite in the browser.** The database for `?v=N` is built from
  `versions/*/migration.sql` and `seed.sql`, 1 to N in order, and saved in the
  browser, one database per version. **Reset data** seeds it again.
- **The data contract.** Screens read and write only through typed functions
  named in each version's spec (`listTools`, `reserveTool`, `recordCondition`).
  The app implements the same names, arguments, return shapes and error codes
  against its real backend.
- **Every state is reachable.** The seeds hold a free drill, a held ladder, a
  member at the three-loan limit, and a returned drill waiting four days for its
  check. Errors are not rows, so **Force state** raises them inside the data
  call (signed out, not permitted, unavailable, a failed write).
- **Pages beside the app's screens.** **Roadmap** shows v1 (shipped) and v2
  (current) and opens each at `?v=ID`. **Composites** draws ToolCard and
  ConditionCheck in every state.

## Files

This example carries no screen code: it shows the format, and the files a real
prototype adds (its registry config, composites, screens and data functions) sit
in `prototype/` beside this README. The schema and seeds are not here; they live
in `../versions/`, and nowhere else.
