-- Keep the numbered caption and put the missing filename where the artwork goes.
local function missing_source(span)
  if span.classes:includes("placeholder") and span.classes:includes("image") then
    return span.attributes["original-image-src"]
  end
end

local function keep_caption_once(figure)
  local caption = pandoc.utils.stringify(figure.caption.long)
  figure.content = figure.content:walk({
    Span = function(span)
      if missing_source(span) and pandoc.utils.stringify(span.content) == caption then
        span.content = {}
        return span
      end
    end
  })
  return figure
end

local function label_missing_image(span)
  local source = missing_source(span)
  if not source then return end
  local label = "[Missing image]"
  if source ~= "" then
    label = "[Missing image (" .. source:gsub("%%20", " ") .. ")]"
  end
  -- Inline images can have descriptive text that is not repeated in a caption.
  if #span.content > 0 then span.content:insert(pandoc.Space()) end
  span.content:insert(pandoc.Emph(label))
  return span
end

function Pandoc(doc)
  return pandoc.mediabag.fill(doc):walk({
    traverse = "topdown",
    Figure = keep_caption_once,
    Span = label_missing_image
  })
end
