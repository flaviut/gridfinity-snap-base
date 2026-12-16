<script lang="ts">
  import { onMount } from 'svelte'
  import referenceStl from '../slicer-reference.stl?url'
  import type { Settings } from './drawer'
  import type { Request, Response } from './generator.worker'

  const fillers = [
    { name: 'widthFill', label: 'Width filler', ends: ['left', 'right'], initial: 'both' },
    { name: 'depthFill', label: 'Depth filler', ends: ['top', 'bottom'], initial: 'top' },
  ] as const
  const edges = {
    left: { label: 'Left', band: 'M3 3h7v22H3Z' },
    right: { label: 'Right', band: 'M30 3h7v22h-7Z' },
    top: { label: 'Back', band: 'M3 3h34v6H3Z' },
    bottom: { label: 'Front', band: 'M3 19h34v6H3Z' },
  }

  let form: HTMLFormElement
  let reference: HTMLInputElement
  let worker: Worker | undefined
  let timer: number | undefined
  let version = 0
  let status = $state('Planning…')
  let summary = ''
  let svg = $state<string>()
  let printable = $state(false)
  let exporting = $state(false)
  let error = $state(false)

  onMount(() => {
    changed()
    return () => {
      clearTimeout(timer)
      worker?.terminate()
      show()
    }
  })

  function show(next?: string) {
    if (svg) URL.revokeObjectURL(svg)
    svg = next === undefined ? undefined : URL.createObjectURL(new Blob([next], { type: 'image/svg+xml' }))
  }

  function changed() {
    version++
    printable = false
    clearTimeout(timer)
    const invalid = form.querySelector<HTMLInputElement>('input:invalid')
    if (invalid) {
      error = true
      status = `${invalid.labels?.[0]?.textContent?.trim()}: ${invalid.validationMessage}`
      show()
      return
    }

    error = false
    status = 'Planning…'
    timer = window.setTimeout(build, 150)
  }

  function build() {
    const fields = new FormData(form)
    const settings: Settings = {
      width: Number(fields.get('width')),
      depth: Number(fields.get('depth')),
      widthFill: fields.get('widthFill') as Settings['widthFill'],
      depthFill: fields.get('depthFill') as Settings['depthFill'],
    }
    send({ type: 'build', version, settings, file: reference.files?.[0] })
  }

  function send(request: Request) {
    try {
      if (!worker) {
        worker = new Worker(new URL('./generator.worker.ts', import.meta.url), { type: 'module' })
        worker.onmessage = receive
        worker.onerror = fail
      }
      worker.postMessage(request)
    } catch {
      fail()
    }
  }

  function receive({ data }: MessageEvent<Response>) {
    if (data.version !== version) return
    switch (data.type) {
      case 'preview':
        show(data.svg)
        status = summary = data.summary
        printable = data.printable
        break
      case 'file':
        save(data.name, data.bytes)
        status = summary
        break
      case 'error':
        error = true
        status = data.message
        if (!exporting) show()
        break
    }
    exporting = false
  }

  function fail() {
    worker?.terminate()
    worker = undefined
    printable = exporting = false
    error = true
    status = 'Could not start the generator.'
    show()
  }

  function download(event: SubmitEvent) {
    event.preventDefault()
    if (!printable || exporting) return

    exporting = true
    error = false
    status = 'Preparing G-code…'
    send({ type: 'export', version })
  }

  function save(name: string, bytes: Uint8Array<ArrayBuffer>) {
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/zip' }))
    const link = document.createElement('a')
    link.href = url
    link.download = name
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
</script>

<form bind:this={form} oninput={changed} onsubmit={download}>
  <fieldset disabled={exporting}>
    <legend>Drawer</legend>
    <div class="fields">
      <label>Width (mm) <input name="width" type="number" required min="42" max="2000" step="any" value="565"></label>
      <label>Depth (mm) <input name="depth" type="number" required min="42" max="2000" step="any" value="368"></label>
      {#each fillers as { name, label, ends, initial } (name)}
        {@const choices = [ends[0], 'both', ends[1]] as const}
        <fieldset class="filler">
          <legend>{label}</legend>
          <div class="filler-options">
            {#each choices as value (value)}
              <label class="filler-choice">
                <input type="radio" {name} {value} checked={value === initial}>
                <span>
                  <svg viewBox="0 0 40 28" aria-hidden="true">
                    {#each value === 'both' ? ends : [value] as side (side)}
                      <path d={edges[side].band}/>
                    {/each}
                    <rect x="3" y="3" width="34" height="22"/>
                  </svg>
                  {value === 'both' ? 'Both' : edges[value].label}
                </span>
              </label>
            {/each}
          </div>
        </fieldset>
      {/each}
    </div>
  </fieldset>
  <fieldset disabled={exporting}>
    <legend>How to print</legend>
    <ol class="print-steps">
      <li>Open the <a href={referenceStl} download="slicer-reference.stl">reference STL</a> in OrcaSlicer. It’s for slicing only, not printing.</li>
      <li>Slice with your Klipper profile (0.6 mm nozzle), then export G-code.</li>
      <li>
        <label>Select the exported G-code to load your printer and filament settings.
          <input bind:this={reference} name="reference" type="file" accept=".gcode,.gco,.g">
        </label>
      </li>
      <li>
        <button type="submit" disabled={!printable || exporting}>Download print ZIP</button>
        <p>Unzip it and follow the copy count in each G-code filename. <code>print-2x</code> means twice.</p>
        <p>Match the plate numbers in the filenames to <code>assembly.svg</code>.</p>
      </li>
    </ol>
  </fieldset>
  <section id="faq" aria-labelledby="faq-title">
    <h2 id="faq-title">FAQ</h2>
    <details>
      <summary>Which profiles work?</summary>
      <p>Use Klipper with a 0.6 mm nozzle, relative extrusion (M83), slicer-controlled retraction and one filament in slot 1. Keep both first and regular layers at or below 0.4 mm.</p>
    </details>
    <details>
      <summary>How does the base fit my bed?</summary>
      <p>The generator splits the base between cells to fit your rectangular bed, avoiding rectangular exclusions and leaving 3 mm per side for the skirt. Several plates can share a print.</p>
    </details>
    <details>
      <summary>Is my G-code uploaded?</summary>
      <p>No. Your browser reads the file and builds the ZIP locally.</p>
    </details>
  </section>
</form>

<section id="preview" aria-label="Drawer preview">
  <p class:error role="status">{status}</p>
  {#if svg}
    <div class="preview"><img src={svg} alt="Top-down drawer layout with snap springs"></div>
  {/if}
</section>
