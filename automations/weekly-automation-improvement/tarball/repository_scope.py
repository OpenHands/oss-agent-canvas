import re


def resolve(config):
    scope = config.get("work_scope", config.get("repair_scope", "any_authorized"))
    if scope not in ("customer_stack", "any_authorized"):
        raise ValueError("work_scope must be customer_stack or any_authorized")
    repositories = config.get("repositories", {})
    if not isinstance(repositories, dict):
        raise ValueError("repositories must map repository names to checkouts")
    names = [config["repository"], *repositories]
    if any(
        not isinstance(name, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", name)
        for name in names
    ):
        raise ValueError("Invalid repository slug")
    for name, source in repositories.items():
        identity = source.get("repository", name) if isinstance(source, dict) else None
        if not isinstance(identity, str) or identity.casefold() != name.casefold():
            raise ValueError(
                "Repository checkout configuration must match its catalog name"
            )
    return {"scope": scope, "repositories": sorted(set(names), key=str.casefold)}


def permits(policy, repository):
    return policy["scope"] == "any_authorized" or repository.casefold() in {
        name.casefold() for name in policy["repositories"]
    }
