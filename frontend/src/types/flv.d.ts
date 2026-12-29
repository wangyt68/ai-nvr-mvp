declare module 'flv.js' {
  export interface FlvPlayerConfig {
    type?: string
    url?: string
    container?: HTMLElement
    enableWorker?: boolean
    lowLatencyMode?: boolean
    backBufferLength?: number
    [key: string]: unknown
  }
  export interface FlvPlayer {
    attachMediaElement(el: HTMLMediaElement): void
    load(): void
    play(): Promise<void> | void
    pause(): void
    unload(): void
    destroy(): void
    on(event: string, listener: (...args: unknown[]) => void): void
    off(event: string, listener: (...args: unknown[]) => void): void
  }
  const flvjs: {
    isSupported(): boolean
    createPlayer(config: FlvPlayerConfig): FlvPlayer
    getFeatureList(): Record<string, boolean>
  }
  export default flvjs
}
