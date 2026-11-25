/** Artwork handed from another area (e.g. a project iteration) to the Plot Dashboard. */
export interface PendingArtwork {
  name: string
  svg: string
  /** The project it comes from: its plot settings (pen heights, speeds) apply. */
  project?: string
}

export const handoff = $state<{ artwork: PendingArtwork | null }>({ artwork: null })
