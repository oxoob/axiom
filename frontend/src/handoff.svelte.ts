/** Artwork handed from another area (e.g. a project iteration) to the Plot Dashboard. */
export interface PendingArtwork {
  name: string
  svg: string
}

export const handoff = $state<{ artwork: PendingArtwork | null }>({ artwork: null })
