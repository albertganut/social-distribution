def get_base_url(request):
    """Get the base URL for constructing FQIDs"""
    return f"{request.scheme}://{request.get_host()}"


def serialize_author(author, request, **kwargs):
    """
    Serialize author to API format.
    """
    base_url = get_base_url(request)

    if author.is_local:
        fqid = author.fqid or f"{base_url}/api/authors/{author.id}"
        web = author.web or f"{base_url}/authors/{author.id}"
        host = author.host or f"{base_url}/api/"
    else:
        fqid = author.fqid
        web = author.web
        host = author.host

    return {
        "type": "author",
        "id": fqid,
        "host": host,
        "displayName": author.display_name or author.username or "",
        "github": author.github or "",
        "profileImage": author.profile_image or "",
        "web": web,
        "url": fqid
    }


def serialize_follow_request(requester, requestee):
    # requester and requestee are the author json objects already
    return {
        "type": "follow",
        "summary": f"actor wants to follow object",
        "actor": requester,
        "object": requestee
    }