"""
Tools for the Japanese Sake Guide Agent.

This module provides tools for searching sake information from:
- The local sakenowa ranking snapshot (utils/sake_ranking_fallback.json, refreshed daily)
- Sake ranking websites (sakenowa.com, saketime.jp)
- General web search via Tavily
- Social media content via Tavily web search
- Location-based searches for sake shops and restaurants using Google Places API
"""
from itertools import chain, zip_longest
from typing import Optional, List, Callable, Dict, Any
import json
from langchain_core.tools import tool
from tavily import TavilyClient
import googlemaps
from googlemaps.exceptions import ApiError

from utils.maps_links import _google_maps_directions_url, _google_maps_place_url
from utils.sake_rankings import (
    FLAVOR_TYPES,
    filter_entries,
    load_ranking_data,
    load_ranking_entries,
    normalize_flavor,
    normalize_prefecture,
)


def _is_japanese(text: str) -> bool:
    """
    Check if the text contains Japanese characters.

    Args:
        text: Text to check

    Returns:
        True if the text contains Japanese characters
    """
    for char in text:
        if (
            '\u3040' <= char <= '\u309f' or  # Hiragana
            '\u30a0' <= char <= '\u30ff' or  # Katakana
            '\u4e00' <= char <= '\u9fff'     # CJK Unified Ideographs (Kanji)
        ):
            return True
    return False


def _sanitize_hashtag(text: str) -> str:
    """
    Convert text to a valid hashtag format.

    Args:
        text: Text to convert to hashtag

    Returns:
        Sanitized hashtag string (without #)
    """
    # Remove spaces and special characters, keep Japanese characters
    sanitized = ""
    for char in text:
        if char.isalnum() or (
            '\u3040' <= char <= '\u309f' or  # Hiragana
            '\u30a0' <= char <= '\u30ff' or  # Katakana
            '\u4e00' <= char <= '\u9fff'     # Kanji
        ):
            sanitized += char
    return sanitized.lower()


def _interleave(result_lists: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """
    Merge result lists round-robin: every list's 1st item, then every 2nd item, ...

    The merged list is cut to 10 places. Plain concatenation let the first keyword
    (up to 20 results) take every slot, so "both" searches never showed a restaurant.
    """
    return [
        item
        for item in chain.from_iterable(zip_longest(*result_lists))
        if item is not None
    ]


def create_sake_tools(
    tavily_api_key: str,
    instagram_access_token: Optional[str] = None,  # Kept for backward compatibility, not used
    google_maps_api_key: Optional[str] = None,
) -> List[Callable]:
    """
    Create tools for the sake guide agent with API keys bound.

    Args:
        tavily_api_key: API key for Tavily search
        instagram_access_token: Deprecated, kept for backward compatibility
        google_maps_api_key: API key for Google Maps and Places API

    Returns:
        List of tool functions ready to use with LangGraph
    """
    tavily_client = TavilyClient(api_key=tavily_api_key)
    gmaps_client = googlemaps.Client(key=google_maps_api_key) if google_maps_api_key else None

    @tool
    def get_sake_rankings(flavor: str = "", prefecture: str = "", top_n: int = 10) -> str:
        """
        Get the current sakenowa.com top-50 sake ranking from local structured data.

        This is the PREFERRED tool for ranking, popularity and recommendation queries:
        it is instant, needs no web search, and returns exact rank, prefecture and
        flavour profile for each brand. Only fall back to search_sake_rankings when
        the user needs something this data does not cover (e.g. a specific grade such
        as daiginjo, or editorial "best of" articles).

        Args:
            flavor: Optional flavour filter. One of Fruity (華やか), Mellow (芳醇),
                    Full Body (重厚), Mild (穏やか), Dry (ドライ), Light (軽快),
                    Sparkling. Japanese and romaji spellings are accepted.
            prefecture: Optional prefecture filter, in kanji or romaji
                        (e.g. "山形", "Yamagata", "山形県").
            top_n: Maximum number of entries to return (default 10, max 50).

        Returns:
            Ranked list of sake with rank, name, prefecture and flavour profile.
        """
        try:
            data = load_ranking_data()
            entries = load_ranking_entries()
        except (OSError, ValueError) as e:
            return f"Error loading local ranking data: {str(e)}"

        if not entries:
            return "Local ranking data is empty. Use search_sake_rankings instead."

        # Resolve the filters, telling the model exactly what went wrong so it can retry.
        canonical_flavor = None
        if flavor:
            canonical_flavor = normalize_flavor(flavor)
            if not canonical_flavor:
                return (
                    f"Unknown flavour '{flavor}'. Valid values: "
                    + ", ".join(n for n in FLAVOR_TYPES if n != "Unknown")
                )

        canonical_prefecture = None
        if prefecture:
            canonical_prefecture = normalize_prefecture(prefecture)
            if not canonical_prefecture:
                return (
                    f"Unknown prefecture '{prefecture}'. Use a Japanese prefecture "
                    "name in kanji or romaji (e.g. 山形 / Yamagata)."
                )

        top_n = max(1, min(int(top_n or 10), 50))
        matches = filter_entries(
            entries,
            flavor=canonical_flavor,
            prefecture=canonical_prefecture,
            top_n=top_n,
        )

        if not matches:
            criteria = " and ".join(
                part for part in [
                    f"flavour '{canonical_flavor}'" if canonical_flavor else "",
                    f"prefecture '{canonical_prefecture}'" if canonical_prefecture else "",
                ] if part
            )
            return (
                f"No sake in the current top {len(entries)} match {criteria}. "
                "Try a different filter, or use search_sake_rankings for a wider search."
            )

        as_of = data.get("as_of") or "unknown date"
        header = f"Sakenowa overall ranking (top {len(entries)}, as of {as_of})"
        if canonical_flavor or canonical_prefecture:
            filters = ", ".join(
                part for part in [
                    f"flavour={canonical_flavor}" if canonical_flavor else "",
                    f"prefecture={canonical_prefecture}" if canonical_prefecture else "",
                ] if part
            )
            header += f" — filtered by {filters}"

        output = [header, "-" * 50]
        for entry in matches:
            info = FLAVOR_TYPES.get(entry["flavor_type"], FLAVOR_TYPES["Unknown"])
            output.append(
                f"#{entry['rank']}. {entry['name']} — {entry['prefecture']} — "
                f"{entry['flavor_type']} ({info['ja']}: {info['desc']})"
            )
        output.append(
            "\nFlavour profiles come from sakenowa's six-axis flavour chart "
            "(dominant axis per brand). Use search_sake_info for tasting notes, "
            "breweries and food pairings for any brand above."
        )
        return "\n".join(output)

    @tool
    def search_sake_rankings(query: str) -> str:
        """
        Search for sake recommendations from ranking websites like sakenowa.com and saketime.jp.
        Use this tool when users ask for sake recommendations, popular sake, or highly-rated sake.

        Args:
            query: Search query about sake recommendations (e.g., "best fruity sake", "top daiginjo", "人気の純米大吟醸")

        Returns:
            Sake ranking information and recommendations from trusted sources.
        """
        is_japanese = _is_japanese(query)

        if is_japanese:
            enhanced_query = f"日本酒 ランキング おすすめ {query}"
        else:
            enhanced_query = f"Japanese sake ranking recommendation {query}"

        try:
            results = tavily_client.search(
                query=enhanced_query,
                search_depth="advanced",
                max_results=8,
                include_domains=["sakenowa.com", "saketime.jp"],
                include_answer=True,
            )

            output = []
            if results.get("answer"):
                output.append(f"Summary: {results['answer']}\n")

            output.append("Ranking Sources Found:")
            for idx, result in enumerate(results.get("results", []), 1):
                output.append(f"\n{idx}. {result.get('title', 'No title')}")
                output.append(f"   URL: {result.get('url', '')}")
                content = result.get('content', '')
                if content:
                    if len(content) > 500:
                        content = content[:500] + "..."
                    output.append(f"   Content: {content}")

            return "\n".join(output) if output else "No ranking information found."

        except Exception as e:
            return f"Error searching sake rankings: {str(e)}"

    @tool
    def search_sake_info(sake_name: str, additional_query: str = "") -> str:
        """
        Search for detailed information about a specific sake brand or brewery.
        Use this tool when users ask about a specific sake by name.

        Args:
            sake_name: Name of the sake to search for (e.g., "Dassai", "獺祭", "Kubota Manju")
            additional_query: Additional search terms (e.g., "tasting notes", "food pairing")

        Returns:
            Detailed information about the specified sake.
        """
        is_japanese = _is_japanese(sake_name)

        if is_japanese:
            search_query = f"日本酒 {sake_name} {additional_query} 特徴 味わい 蔵元"
        else:
            search_query = f"Japanese sake {sake_name} {additional_query} tasting notes brewery review"

        try:
            results = tavily_client.search(
                query=search_query,
                search_depth="advanced",
                max_results=6,
                include_answer=True,
            )

            output = []
            if results.get("answer"):
                output.append(f"Overview: {results['answer']}\n")

            output.append("Detailed Information:")
            for idx, result in enumerate(results.get("results", []), 1):
                output.append(f"\n{idx}. {result.get('title', 'No title')}")
                output.append(f"   Source: {result.get('url', '')}")
                content = result.get('content', '')
                if content:
                    if len(content) > 600:
                        content = content[:600] + "..."
                    output.append(f"   Details: {content}")

            return "\n".join(output) if output else "No detailed information found."

        except Exception as e:
            return f"Error searching sake info: {str(e)}"

    @tool
    def search_social_media_hashtag(hashtag: str, platforms: str = "all") -> str:
        """
        Search for social media content by hashtag related to Japanese sake.
        Searches Twitter/X, Instagram, and Facebook for posts with the specified hashtag.

        Args:
            hashtag: Hashtag to search for (with or without #). Examples: "日本酒", "sake", "獺祭", "dassai"
            platforms: Which platforms to search: "all", "twitter", "instagram", "facebook", or comma-separated like "twitter,instagram"

        Returns:
            Social media content found with the specified hashtag.
        """
        # Clean up the hashtag
        clean_hashtag = hashtag.lstrip('#')
        sanitized_hashtag = _sanitize_hashtag(clean_hashtag)

        results = []
        platform_list = [p.strip().lower() for p in platforms.split(",")] if platforms != "all" else ["twitter", "instagram", "facebook"]

        # Build domain list based on platforms
        include_domains = []
        if "twitter" in platform_list or "x" in platform_list:
            include_domains.extend(["twitter.com", "x.com"])
        if "instagram" in platform_list:
            include_domains.append("instagram.com")
        if "facebook" in platform_list:
            include_domains.append("facebook.com")

        is_japanese = _is_japanese(clean_hashtag)
        if is_japanese:
            search_query = f"#{sanitized_hashtag} 日本酒 sake"
        else:
            search_query = f"#{sanitized_hashtag} Japanese sake 日本酒"

        try:
            search_results = tavily_client.search(
                query=search_query,
                search_depth="advanced",
                max_results=10,
                include_domains=include_domains if include_domains else None,
                include_answer=True,
            )

            if search_results.get("answer"):
                results.append(f"Summary: {search_results['answer']}")

            results.append(f"\nSocial media content for #{sanitized_hashtag}:")
            results.append("-" * 50)

            for idx, result in enumerate(search_results.get("results", []), 1):
                results.append(f"\n{idx}. {result.get('title', 'No title')}")
                results.append(f"   URL: {result.get('url', '')}")
                content = result.get('content', '')
                if content:
                    if len(content) > 300:
                        content = content[:300] + "..."
                    results.append(f"   Content: {content}")

            if len(results) <= 3:  # Only header lines
                return f"No social media content found for hashtag #{sanitized_hashtag}."

            return "\n".join(results)

        except Exception as e:
            return f"Error searching social media: {str(e)}"

    @tool
    def search_twitter_sake(query: str) -> str:
        """
        Search Twitter/X for posts about Japanese sake.
        Use this tool to find discussions, reviews, and trends about sake on Twitter/X.

        Args:
            query: Search query for Twitter/X (e.g., "獺祭", "dassai sake", "日本酒 おすすめ")

        Returns:
            Posts about the specified sake or topic from Twitter/X.
        """
        is_japanese = _is_japanese(query)
        if is_japanese:
            search_query = f"{query} 日本酒 site:twitter.com OR site:x.com"
        else:
            search_query = f"{query} sake 日本酒 site:twitter.com OR site:x.com"

        try:
            results = []
            results.append(f"Twitter/X search results for: {query}")
            results.append("-" * 50)

            search_results = tavily_client.search(
                query=search_query,
                search_depth="advanced",
                max_results=10,
                include_domains=["twitter.com", "x.com"],
                include_answer=True,
            )

            if search_results.get("answer"):
                results.append(f"Summary: {search_results['answer']}\n")

            for idx, result in enumerate(search_results.get("results", []), 1):
                results.append(f"\n{idx}. {result.get('title', 'No title')}")
                results.append(f"   URL: {result.get('url', '')}")
                content = result.get('content', '')
                if content:
                    if len(content) > 300:
                        content = content[:300] + "..."
                    results.append(f"   Content: {content}")

            if len(results) <= 2:  # Only header lines
                return f"No Twitter/X posts found for '{query}'."

            return "\n".join(results)

        except Exception as e:
            return f"Error searching Twitter/X: {str(e)}"

    @tool
    def search_instagram_sake(sake_name: str) -> str:
        """
        Search for Instagram posts about a specific sake.
        Use this tool to find visual content, reviews, and photos about sake on Instagram.

        Args:
            sake_name: Name of the sake to search for on Instagram (e.g., "獺祭", "Dassai", "日本酒")

        Returns:
            Instagram posts and content about the specified sake.
        """
        sanitized_name = _sanitize_hashtag(sake_name)
        is_japanese = _is_japanese(sake_name)

        if is_japanese:
            search_query = f"{sake_name} #{sanitized_name} 日本酒 site:instagram.com"
        else:
            search_query = f"{sake_name} #{sanitized_name} Japanese sake site:instagram.com"

        try:
            results = []
            results.append(f"Instagram content for '{sake_name}':")
            results.append("-" * 50)

            search_results = tavily_client.search(
                query=search_query,
                search_depth="advanced",
                max_results=10,
                include_domains=["instagram.com"],
                include_answer=True,
            )

            if search_results.get("answer"):
                results.append(f"Summary: {search_results['answer']}\n")

            for idx, result in enumerate(search_results.get("results", []), 1):
                results.append(f"\n{idx}. {result.get('title', 'No title')}")
                results.append(f"   URL: {result.get('url', '')}")
                content = result.get('content', '')
                if content:
                    if len(content) > 300:
                        content = content[:300] + "..."
                    results.append(f"   Content: {content}")

            if len(results) <= 2:  # Only header lines
                return f"No Instagram content found for '{sake_name}'."

            return "\n".join(results)

        except Exception as e:
            return f"Error searching Instagram: {str(e)}"

    @tool
    def search_sake_places(
        location: str,
        sake_name: Optional[str] = None,
        search_type: str = "both"
    ) -> str:
        """
        Search for sake-related places using Google Places API with map visualization.

        This unified tool handles two scenarios:
        1. Find restaurants/bars likely to serve a SPECIFIC sake brand (when sake_name is provided)
        2. Find general sake shops/restaurants/izakayas (when sake_name is None)

        Returns location data with photos, reviews, and coordinates for interactive map display.

        Args:
            location: City, region, or area to search (e.g., "Tokyo", "Kyoto", "東京", "京都")
            sake_name: Optional. Specific sake brand to search for (e.g., "写楽", "獺祭", "Dassai", "Kubota").
                       If provided, searches for places serving this sake. If None, searches for general sake locations.
            search_type: Type of venue - "shop" (sake shops/liquor stores), "restaurant" (restaurants/izakayas/bars), or "both".
                        Only used when sake_name is None.

        Returns:
            JSON string with location information including names, addresses, coordinates, photos, and reviews for map display.
        """
        if not gmaps_client:
            return "Google Maps API key not configured. Please add GOOGLE_MAPS_API_KEY to your secrets."

        is_japanese = _is_japanese(location if not sake_name else sake_name)

        try:
            print(f"DEBUG: search_sake_places called with location='{location}', sake_name='{sake_name}', search_type='{search_type}'")

            # Geocode the location to get coordinates
            print(f"DEBUG: Geocoding location: {location}")
            geocode_result = gmaps_client.geocode(location)
            if not geocode_result:
                error_msg = f"Could not find location: {location}. Please try a different search term."
                print(f"DEBUG: {error_msg}")
                return error_msg

            center_location = geocode_result[0]['geometry']['location']
            lat, lng = center_location['lat'], center_location['lng']
            print(f"DEBUG: Geocoded to ({lat}, {lng})")

            output = []
            locations_data = []

            # Build header message
            if sake_name:
                if is_japanese:
                    output.append(f"{location}で{sake_name}を取り扱っている可能性のあるお店をご紹介します（在庫は店舗にご確認ください）:")
                else:
                    output.append(f"Places in {location} that may serve {sake_name} (please confirm with the venue):")
            else:
                if is_japanese:
                    output.append(f"{location}の日本酒スポットをいくつかご紹介します:")
                else:
                    output.append(f"Sake locations in {location}:")
            output.append("-" * 50)

            # Build search keywords
            search_keywords = []

            if sake_name:
                # Specific sake brand search - use text search
                if is_japanese:
                    search_keywords.extend([
                        f"{sake_name} 居酒屋",
                        f"{sake_name} 日本酒バー",
                        f"{sake_name} レストラン",
                        f"{sake_name} 日本酒",
                    ])
                else:
                    search_keywords.extend([
                        f"{sake_name} sake restaurant",
                        f"{sake_name} izakaya",
                        f"{sake_name} sake bar",
                        f"{sake_name} Japanese restaurant",
                    ])
            else:
                # General sake location search - use nearby search
                if search_type in ["shop", "both"]:
                    if is_japanese:
                        search_keywords.extend(["日本酒販売店", "酒屋", "日本酒専門店"])
                    else:
                        search_keywords.extend(["sake shop", "liquor store sake"])

                if search_type in ["restaurant", "both"]:
                    if is_japanese:
                        search_keywords.extend(["日本酒レストラン", "居酒屋", "日本酒バー"])
                    else:
                        search_keywords.extend(["sake restaurant", "izakaya", "sake bar"])

            print(f"DEBUG: Searching with {len(search_keywords)} keywords: {search_keywords}")

            # Search for places
            results_by_keyword = []
            api_errors = []

            for keyword in search_keywords:
                try:
                    print(f"DEBUG: Searching for keyword: {keyword}")

                    if sake_name:
                        # Use text search for specific sake brands (better results)
                        places_result = gmaps_client.places(
                            query=keyword,
                            location=(lat, lng),
                            radius=10000,  # 10km radius for specific sake
                            language='ja' if is_japanese else 'en'
                        )
                    else:
                        # Use nearby search for general locations
                        places_result = gmaps_client.places_nearby(
                            location=(lat, lng),
                            radius=5000,  # 5km radius for general search
                            keyword=keyword,
                            language='ja' if is_japanese else 'en'
                        )

                    num_results = len(places_result.get('results', []))
                    print(f"DEBUG: Found {num_results} results for '{keyword}'")
                    results_by_keyword.append(places_result.get('results', []))

                except Exception as e:
                    error_detail = f"Error searching for '{keyword}': {str(e)}"
                    print(f"DEBUG: {error_detail}")
                    api_errors.append(error_detail)
                    continue

            all_places = _interleave(results_by_keyword)
            print(f"DEBUG: Total places found before deduplication: {len(all_places)}")

            if not all_places and api_errors:
                # All API calls failed
                error_summary = "\n".join(api_errors[:3])  # Show first 3 errors
                return f"Google Maps API error while searching for locations:\n{error_summary}\n\nPlease check:\n1. Places API is enabled in Google Cloud Console\n2. Your API key has access to Places API\n3. Billing is enabled for your Google Cloud project"

            # Remove duplicates based on place_id
            seen_ids = set()
            unique_places = []
            for place in all_places:
                place_id = place.get('place_id')
                if place_id and place_id not in seen_ids:
                    seen_ids.add(place_id)
                    unique_places.append(place)

            print(f"DEBUG: Unique places after deduplication: {len(unique_places)}")

            # Limit to top 10 places
            unique_places = unique_places[:10]
            print(f"DEBUG: Processing top {len(unique_places)} places")

            # Fetch detailed information for each place
            for idx, place in enumerate(unique_places, 1):
                place_id = place.get('place_id')
                name = place.get('name', 'Unknown')
                address = place.get('formatted_address', place.get('vicinity', ''))

                # Get place details including photos and reviews
                try:
                    # The library only accepts the singular 'photo' (the response key is
                    # still 'photos') and raises ValueError on any unknown field.
                    place_details = gmaps_client.place(
                        place_id=place_id,
                        language='ja' if is_japanese else 'en',
                        fields=['name', 'formatted_address', 'geometry', 'rating', 'user_ratings_total',
                                'photo', 'reviews', 'website', 'formatted_phone_number', 'opening_hours', 'url']
                    ).get('result', {})

                    # Extract information
                    full_address = place_details.get('formatted_address', address)
                    rating = place_details.get('rating', 0)
                    total_ratings = place_details.get('user_ratings_total', 0)
                    website = place_details.get('website', '')
                    phone = place_details.get('formatted_phone_number', '')
                    location_coords = place_details.get('geometry', {}).get('location', {'lat': 0, 'lng': 0})

                    # Link to the place page (shop), never a bare coordinate pin
                    place_lat = location_coords.get('lat', 0)
                    place_lng = location_coords.get('lng', 0)
                    google_maps_url = _google_maps_place_url(
                        place_id,
                        name=place_details.get('name', name),
                        address=full_address,
                        lat=place_lat,
                        lng=place_lng,
                        canonical_url=place_details.get('url', ''),
                    )
                    directions_url = _google_maps_directions_url(
                        place_id,
                        name=place_details.get('name', name),
                        address=full_address,
                        lat=place_lat,
                        lng=place_lng,
                    )

                    # Extract photos (up to 3)
                    photos = []
                    photos_data = place_details.get('photos', [])[:3]
                    for photo in photos_data:
                        photo_ref = photo.get('photo_reference')
                        if photo_ref:
                            photos.append({
                                'photo_reference': photo_ref,
                                'width': photo.get('width', 400),
                                'height': photo.get('height', 400)
                            })

                    # Extract reviews (up to 3)
                    reviews = []
                    reviews_data = place_details.get('reviews', [])[:3]
                    for review in reviews_data:
                        reviews.append({
                            'author': review.get('author_name', 'Anonymous'),
                            'rating': review.get('rating', 0),
                            'text': review.get('text', '')[:200],  # Limit review length
                            'time': review.get('relative_time_description', '')
                        })

                    # Add to output
                    output.append(f"\n{idx}. {name}")
                    output.append(f"   Address: {full_address}")
                    if rating > 0:
                        output.append(f"   Rating: {rating}⭐ ({total_ratings} reviews)")
                    if website:
                        output.append(f"   Website: {website}")
                    if google_maps_url:
                        output.append(f"   Google Maps: {google_maps_url}")
                    if phone:
                        output.append(f"   Phone: {phone}")

                    # Store location data for map
                    location_data = {
                        "name": name,
                        "address": full_address,
                        "lat": location_coords['lat'],
                        "lng": location_coords['lng'],
                        "rating": rating,
                        "total_ratings": total_ratings,
                        "website": website,
                        "phone": phone,
                        "google_maps_url": google_maps_url,
                        "directions_url": directions_url,
                        "photos": photos,
                        "reviews": reviews,
                        "place_id": place_id
                    }

                    # Add sake_name to location data if searching for specific sake
                    if sake_name:
                        location_data["sake_name"] = sake_name

                    locations_data.append(location_data)

                except Exception as e:
                    # If detailed fetch fails, use basic info
                    print(f"DEBUG: Place details failed for '{name}' ({place_id}): {e}")
                    output.append(f"\n{idx}. {name}")
                    output.append(f"   Address: {address}")

                    # Details failed, but the place_id from the search result is enough
                    # to link to the shop's own Google Maps page
                    place_lat = place.get('geometry', {}).get('location', {}).get('lat', 0)
                    place_lng = place.get('geometry', {}).get('location', {}).get('lng', 0)
                    fallback_url = _google_maps_place_url(
                        place_id, name=name, address=address, lat=place_lat, lng=place_lng
                    )
                    if fallback_url:
                        output.append(f"   Google Maps: {fallback_url}")

                    fallback_data = {
                        "name": name,
                        "address": address,
                        "lat": place_lat,
                        "lng": place_lng,
                        "rating": place.get('rating', 0),
                        "google_maps_url": fallback_url,
                        "directions_url": _google_maps_directions_url(
                            place_id, name=name, address=address, lat=place_lat, lng=place_lng
                        ),
                        "place_id": place_id
                    }

                    if sake_name:
                        fallback_data["sake_name"] = sake_name

                    locations_data.append(fallback_data)

            # Check if we found any locations
            if not locations_data:
                print("DEBUG: No locations found to display")
                if sake_name:
                    if is_japanese:
                        return f"{location}で{sake_name}を取り扱っていそうなお店が見つかりませんでした。別の地域や銘柄で試してください。"
                    else:
                        return f"No places likely to serve {sake_name} found in {location}. Try a different area or sake brand."
                else:
                    return f"No sake locations found in {location}. Try searching a specific neighborhood or district, or try a different search term."

            # Add special marker for map data (the app will parse this)
            print(f"DEBUG: Adding MAP_DATA markers with {len(locations_data)} locations")
            output.append("\n" + "="*50)
            output.append("MAP_DATA_START")

            map_data = {
                "search_location": location,
                "center_lat": lat,
                "center_lng": lng,
                "locations": locations_data
            }

            if sake_name:
                map_data["sake_name"] = sake_name

            map_json = json.dumps(map_data, ensure_ascii=False)
            output.append(map_json)
            output.append("MAP_DATA_END")
            output.append("="*50)

            # Add footer message
            if sake_name:
                if is_japanese:
                    output.append("\n地図情報も参考にしてください。")
                else:
                    output.append("\nPlease refer to the map for more details.")
            else:
                if is_japanese:
                    output.append("\n他にも多くの場所がありますので、興味がある方は訪れてみてください。地図情報も参考にしてください。")
                else:
                    output.append("\nThere are many other locations as well. Please refer to the map for more details.")

            result = "\n".join(output)
            print(f"DEBUG: Returning result with {len(result)} characters, contains MAP_DATA: {'MAP_DATA' in result}")
            return result

        except ApiError as e:
            error_msg = f"Google Maps API error: {str(e)}. Please check your API key and quota."
            print(f"DEBUG: {error_msg}")
            return error_msg
        except Exception as e:
            if sake_name:
                error_msg = f"Error searching for restaurants with {sake_name}: {str(e)}"
            else:
                error_msg = f"Error searching sake locations: {str(e)}"
            print(f"DEBUG: {error_msg}")
            import traceback
            traceback.print_exc()
            return error_msg

    @tool
    def search_sake_online_shops(sake_name: str) -> str:
        """
        Search for a specific sake available on online shops specializing in Japanese sake.
        Use this tool when users ask where they can buy a specific sake online, or want to purchase sake via the internet.

        Searches the following online sake shops:
        - jizake.com (地酒.com)
        - matsuzaki-shop.jp (松崎酒店)
        - sakenomy.jp (サケノミー)
        - yajima-jizake.co.jp (矢島酒店)
        - ikedasaketen.com (池田酒店)
        - souta-shoten.shop (創太商店)
        - uekiya-shouten.com (植木屋商店)
        - shundei.official.ec (旬醍)

        Args:
            sake_name: Name of the sake to search for (e.g., "獺祭", "Dassai", "久保田", "写楽")

        Returns:
            Search results from online sake shops with product listings and URLs.
        """
        is_japanese = _is_japanese(sake_name)

        if is_japanese:
            search_query = f"日本酒 {sake_name} 購入 通販"
        else:
            search_query = f"日本酒 sake {sake_name} buy"

        online_shop_domains = [
            "jizake.com",
            "matsuzaki-shop.jp",
            "sakenomy.jp",
            "yajima-jizake.co.jp",
            "ikedasaketen.com",
            "souta-shoten.shop",
            "uekiya-shouten.com",
            "shundei.official.ec",
        ]

        try:
            results = tavily_client.search(
                query=search_query,
                search_depth="advanced",
                max_results=10,
                include_domains=online_shop_domains,
                include_answer=True,
            )

            output = []
            if results.get("answer"):
                output.append(f"Summary: {results['answer']}\n")

            if is_japanese:
                output.append(f"「{sake_name}」のオンラインショップ検索結果:")
            else:
                output.append(f"Online shop results for '{sake_name}':")
            output.append("-" * 50)

            for idx, result in enumerate(results.get("results", []), 1):
                title = result.get('title', 'No title')
                url = result.get('url', '')
                content = result.get('content', '')
                if content and len(content) > 500:
                    content = content[:500] + "..."

                output.append(f"\n{idx}. {title}")
                output.append(f"   URL: {url}")
                if content:
                    output.append(f"   Details: {content}")

            if len(output) <= 3:  # Only header lines
                if is_japanese:
                    return (
                        f"「{sake_name}」はオンラインショップでは見つかりませんでした。"
                        f"以下のショップで直接検索してみてください:\n"
                        f"- https://www.jizake.com/c/sake/\n"
                        f"- https://matsuzaki-shop.jp/shop/product_categories/sake\n"
                        f"- https://www.sakenomy.jp/\n"
                        f"- https://www.yajima-jizake.co.jp/\n"
                        f"- https://ikedasaketen.com/\n"
                        f"- https://souta-shoten.shop/\n"
                        f"- https://uekiya-shouten.com/\n"
                        f"- https://shundei.official.ec/"
                    )
                else:
                    return (
                        f"No results found for '{sake_name}' on online shops. "
                        f"You can try searching directly on these shops:\n"
                        f"- https://www.jizake.com/c/sake/\n"
                        f"- https://matsuzaki-shop.jp/shop/product_categories/sake\n"
                        f"- https://www.sakenomy.jp/\n"
                        f"- https://www.yajima-jizake.co.jp/\n"
                        f"- https://ikedasaketen.com/\n"
                        f"- https://souta-shoten.shop/\n"
                        f"- https://uekiya-shouten.com/\n"
                        f"- https://shundei.official.ec/"
                    )

            return "\n".join(output)

        except Exception as e:
            return f"Error searching online sake shops: {str(e)}"

    # Return all tools
    return [
        get_sake_rankings,
        search_sake_rankings,
        search_sake_info,
        search_social_media_hashtag,
        search_twitter_sake,
        search_instagram_sake,
        search_sake_places,
        search_sake_online_shops,
    ]
