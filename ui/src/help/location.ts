export interface HelpLocation {
  readonly page: string;
  readonly anchor?: string;
}

export interface HelpRequest {
  readonly topic: string;
  readonly legacyAnchor?: string;
  readonly origin?: HTMLElement;
}

export type OpenHelp = ( topic: string, legacyAnchor?: string, origin?: HTMLElement ) => void;

export const HELP_HOME = 'docs/README.md';
