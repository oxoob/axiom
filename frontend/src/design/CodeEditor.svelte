<script lang="ts">
  // A Python code editor (CodeMirror 6) for generator scripts: read-only for viewing, or
  // editable for hand edits. Only the CodeMirror packages it needs are loaded (no
  // autocomplete, lint or search). Colours come from the app's CSS variables, so it follows
  // light and dark mode.
  import { defaultKeymap, history, historyKeymap, indentLess, indentMore } from '@codemirror/commands'
  import { python } from '@codemirror/lang-python'
  import { bracketMatching, HighlightStyle, indentOnInput, indentUnit, syntaxHighlighting } from '@codemirror/language'
  import { Compartment, EditorSelection, EditorState } from '@codemirror/state'
  import { drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers } from '@codemirror/view'
  import { tags } from '@lezer/highlight'
  import { onDestroy, onMount } from 'svelte'

  let {
    value,
    readonly = false,
    label = 'Generator script',
    onchange,
    onrun,
  }: {
    value: string
    readonly?: boolean
    label?: string
    onchange?: (value: string) => void
    onrun?: () => void
  } = $props()

  let host: HTMLDivElement
  let view: EditorView | null = null
  const editable = new Compartment()

  const highlight = HighlightStyle.define([
    { tag: [tags.keyword, tags.controlKeyword, tags.definitionKeyword, tags.moduleKeyword], color: 'var(--code-keyword)' },
    { tag: [tags.string, tags.special(tags.string)], color: 'var(--code-string)' },
    { tag: [tags.number, tags.bool, tags.null], color: 'var(--code-number)' },
    { tag: tags.comment, color: 'var(--muted)', fontStyle: 'italic' },
    { tag: [tags.function(tags.definition(tags.variableName)), tags.definition(tags.className)], color: 'var(--code-def)' },
    { tag: tags.self, color: 'var(--code-keyword)' },
  ])

  const theme = EditorView.theme({
    '&': {
      fontSize: '0.85rem',
      border: '1px solid var(--line)',
      borderRadius: '6px',
      background: 'var(--bg)',
      color: 'var(--fg)',
      maxHeight: '28rem',
    },
    '&.cm-focused': { outline: '2px solid var(--accent)', outlineOffset: '-1px' },
    '.cm-scroller': { fontFamily: 'ui-monospace, monospace', overflow: 'auto' },
    '.cm-content': { caretColor: 'var(--fg)' },
    '.cm-gutters': { background: 'var(--card)', color: 'var(--muted)', border: 'none', borderRight: '1px solid var(--line)' },
    '.cm-activeLine, .cm-activeLineGutter': { background: 'var(--code-active)' },
    '&.cm-focused .cm-selectionBackground, .cm-selectionBackground': { background: 'var(--code-selection) !important' },
    '.cm-matchingBracket': { background: 'var(--code-selection)', outline: '1px solid var(--muted)' },
    '.cm-cursor': { borderLeftColor: 'var(--fg)' },
  })

  function editableExtensions(ro: boolean) {
    return [EditorState.readOnly.of(ro), EditorView.editable.of(!ro), ro ? [] : [highlightActiveLine(), highlightActiveLineGutter()]]
  }

  onMount(() => {
    view = new EditorView({
      parent: host,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(),
          history(),
          drawSelection(),
          indentOnInput(),
          bracketMatching(),
          indentUnit.of('    '),
          python(),
          syntaxHighlighting(highlight),
          theme,
          EditorView.contentAttributes.of({ 'aria-label': label }),
          keymap.of([
            { key: 'Mod-Enter', run: () => (onrun?.(), true) },
            { key: 'Tab', run: indentMore, shift: indentLess },
            ...defaultKeymap,
            ...historyKeymap,
          ]),
          editable.of(editableExtensions(readonly)),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) onchange?.(update.state.doc.toString())
          }),
        ],
      }),
    })
  })

  onDestroy(() => view?.destroy())

  // A new value from outside (another iteration, Revert): replace the text, keeping the
  // undo history so a Revert can be undone.
  $effect(() => {
    const next = value
    if (view && next !== view.state.doc.toString()) {
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: next } })
    }
  })

  $effect(() => {
    const ro = readonly
    view?.dispatch({ effects: editable.reconfigure(editableExtensions(ro)) })
  })

  /** Put the cursor at the start of a line (1-based) and scroll it into view. */
  export function goto(line: number) {
    if (!view) return
    const target = view.state.doc.line(Math.min(Math.max(1, line), view.state.doc.lines))
    view.dispatch({ selection: EditorSelection.cursor(target.from), effects: EditorView.scrollIntoView(target.from, { y: 'center' }) })
    view.focus()
  }
</script>

<div class="code-editor" bind:this={host}></div>

<style>
  .code-editor {
    min-width: 0;
  }
</style>
