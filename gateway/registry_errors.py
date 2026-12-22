"""Registry domain errors shared by persistence and presentation."""

class RegistryError(ValueError):
    pass


class RegistryAccessDenied(RegistryError):
    """A tool did not pass the Registry's executable predicate."""


class RegistryConflict(RegistryError):
    """The confirmed bulk selection changed after its preview."""


