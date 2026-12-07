// Hand-written SVG icons, one per node type (M04 D4).
//
// Local React components on purpose: no icon package (M00 D4) and no remote
// asset. Everything is set with SVG attributes, never a `style` attribute or a
// <style> element, so the production CSP (`style-src 'self'`) has nothing to
// block. The icons are decorative: the node label carries the meaning.

import type { ReactNode } from 'react'

function Icon({ children }: { children: ReactNode }) {
  return (
    <svg
      className="node-icon"
      viewBox="0 0 24 24"
      width="20"
      height="20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  )
}

export function ClientIcon() {
  return (
    <Icon>
      <rect x="3" y="4" width="18" height="12" rx="2" />
      <path d="M8 20h8M12 16v4" />
    </Icon>
  )
}

export function CdnIcon() {
  return (
    <Icon>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18" />
    </Icon>
  )
}

export function LoadBalancerIcon() {
  return (
    <Icon>
      <circle cx="12" cy="5" r="2" />
      <path d="M12 7v6M5 17v-4h14v4M12 13v4" />
      <circle cx="5" cy="19" r="2" />
      <circle cx="12" cy="19" r="2" />
      <circle cx="19" cy="19" r="2" />
    </Icon>
  )
}

export function ApiGatewayIcon() {
  return (
    <Icon>
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <path d="M8 12h8M13 9l3 3-3 3" />
    </Icon>
  )
}

export function ServiceIcon() {
  return (
    <Icon>
      <rect x="4" y="6" width="16" height="12" rx="2" />
      <path d="M8 10h8M8 14h5" />
    </Icon>
  )
}

export function WorkerIcon() {
  return (
    <Icon>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1" />
    </Icon>
  )
}

export function CacheIcon() {
  return (
    <Icon>
      <path d="M13 3 5 14h6l-1 7 8-11h-6l1-7z" />
    </Icon>
  )
}

export function DatabaseIcon() {
  return (
    <Icon>
      <ellipse cx="12" cy="6" rx="7" ry="3" />
      <path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3" />
    </Icon>
  )
}

export function ObjectStorageIcon() {
  return (
    <Icon>
      <ellipse cx="12" cy="7" rx="8" ry="2.5" />
      <path d="M4 7l2 13h12l2-13" />
    </Icon>
  )
}

export function MessageQueueIcon() {
  return (
    <Icon>
      <rect x="3" y="8" width="4" height="8" rx="1" />
      <rect x="10" y="8" width="4" height="8" rx="1" />
      <rect x="17" y="8" width="4" height="8" rx="1" />
    </Icon>
  )
}

export function SearchIndexIcon() {
  return (
    <Icon>
      <circle cx="11" cy="11" r="6" />
      <path d="M15.5 15.5 20 20" />
    </Icon>
  )
}

export function ExternalServiceIcon() {
  return (
    <Icon>
      <path d="M7 18h10a4 4 0 0 0 .5-8A6 6 0 0 0 6 9.5 4.3 4.3 0 0 0 7 18z" />
    </Icon>
  )
}

export function OtherIcon() {
  return (
    <Icon>
      <rect x="4" y="4" width="16" height="16" rx="3" />
      <circle cx="8.5" cy="12" r="1" fill="currentColor" />
      <circle cx="12" cy="12" r="1" fill="currentColor" />
      <circle cx="15.5" cy="12" r="1" fill="currentColor" />
    </Icon>
  )
}
