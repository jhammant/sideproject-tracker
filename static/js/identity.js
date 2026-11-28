// Load the display name before rendering labels. All writes use the stable actor "owner".
import { api } from './api.js';

const settings = await api.get('/api/config').catch(() => ({}));
export const ownerName = settings.owner_name || 'You';
export const ownerInSentence = ownerName === 'You' ? 'you' : ownerName;
export const actorLabel = (actor) => actor === 'owner' ? ownerName : actor;
