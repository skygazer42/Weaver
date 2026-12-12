'use client'

import { useState, useEffect } from 'react'
import { Artifact } from '@/types/chat'
import { StorageService } from '@/lib/storage-service'

export function useArtifacts(workspaceId?: string) {
  const [artifacts, setArtifacts] = useState<Artifact[]>([])
  const [isLoading, setIsLoading] = useState(true)

  useEffect(() => {
    const loadArtifacts = () => {
      try {
        const saved = StorageService.getArtifacts<Artifact>(workspaceId)
        setArtifacts(saved.sort((a, b) => b.createdAt - a.createdAt))
      } catch (e) {
        console.error('Failed to load artifacts', e)
      } finally {
        setIsLoading(false)
      }
    }
    loadArtifacts()
  }, [workspaceId])

  const deleteArtifact = (id: string) => {
    const next = StorageService.deleteArtifact(id, workspaceId)
    if (!next) return false
    setArtifacts(next.sort((a, b) => b.createdAt - a.createdAt))
    return true
  }

  return {
    artifacts,
    isLoading,
    deleteArtifact,
  }
}
