// Receipt for the cached plan actually used by the current ten-role job.
import {createHash} from 'node:crypto';
export const colorSchema='CAM_PICKED_TEN_COLORS_V1';
export function reportFor(t,child,v){
 const shades=v?.shades?.map(x=>x.name);
 if(!['SKILL_PLAN_C1717_ART_V2','SKILL_PLAN_C1717_V1'].includes(v?.revision)||
   shades?.length!==7||new Set(shades).size!==7||shades.some(s=>typeof s!=='string'||!s.trim())||
   !Number.isInteger(t.slot)||t.slot<1||t.slot>10)throw Error('invalid_ten_palette');
 const {listing,pack,design,source,placement,slot}=t;
 return {listing,pack,design,source,placement,slot,child,revision:v.revision,
   plan_sha:createHash('sha256').update(JSON.stringify(v)).digest('hex'),shades};
}
export function startColors(t,child,p){
 if(t.color_schema===undefined)return {}; // A pre-upgrade grant can finish unchanged.
 if(t.color_schema!==colorSchema||p.id!==t.pack||p.listing_id!==t.listing||
    p.design_sha256!==t.design||p.source_sha256!==t.source||p.placement!==t.placement)
    throw Error('color_grant_changed');
 return {colors:[reportFor(t,child,p.ten_plan)]};
}
