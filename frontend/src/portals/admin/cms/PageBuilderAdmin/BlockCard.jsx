/** PageBuilder/BlockCard.jsx — individual block card in the page builder. */
/**
 * PageBuilder — Sprint L: Flexible content page builder
 * Block-based custom pages with multiple block types.
 */
import { useState } from "react";
import {
  Trash2, ChevronUp, ChevronDown,
  Type
} from "lucide-react";
import { Button } from "@/components/ui/button";

import { BLOCK_EDITORS } from "./BlockEditors";
import { BLOCK_TYPES } from "./constants";

function BlockCard({ block, index, total, onChange, onDelete, onMoveUp, onMoveDown }) {
  const [expanded, setExpanded] = useState(true);
  const cfg = BLOCK_TYPES.find(b => b.id === block.type);
  const Icon = cfg?.icon || Type;
  const Editor = BLOCK_EDITORS[block.type];

  return (
    <div className="glass-card overflow-hidden shadow-sm">
      {/* Block header */}
      <div className="flex items-center gap-2 p-3 bg-muted/30 border-b cursor-pointer"
           onClick={() => setExpanded(v => !v)}>
        <Icon className="h-4 w-4 text-muted-foreground flex-shrink-0" />
        <span className="font-medium text-sm flex-1">{cfg?.label || block.type}</span>
        <div className="flex items-center gap-1" onClick={e => e.stopPropagation()}>
          <Button size="icon-sm" variant="ghost" onClick={onMoveUp} disabled={index === 0}>
            <ChevronUp className="h-3.5 w-3.5" />
          </Button>
          <Button size="icon-sm" variant="ghost" onClick={onMoveDown} disabled={index === total - 1}>
            <ChevronDown className="h-3.5 w-3.5" />
          </Button>
          <Button size="icon-sm" variant="ghost" className="text-destructive" onClick={onDelete}>
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>
      {/* Block editor */}
      {expanded && Editor && (
        <div className="p-4">
          <Editor block={block} onChange={onChange} />
        </div>
      )}
    </div>
  );
}

// ── Main PageBuilder component ───────────────────────────────────────────────

export default BlockCard;
