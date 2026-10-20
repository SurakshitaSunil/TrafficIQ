// Shared by EventsFeed.jsx and NearbyEvents.jsx so both event lists label sources
// the same way instead of each keeping its own copy.
export function shortSource(sourceName) {
  if (sourceName.includes("deccanherald")) return "Deccan Herald";
  if (sourceName.includes("thehindu")) return "The Hindu";
  if (sourceName.includes("search.rss")) return "r/bangalore (traffic search)";
  if (sourceName.includes("reddit.com")) return "r/bangalore";
  return sourceName;
}
