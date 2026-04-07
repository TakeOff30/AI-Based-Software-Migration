from pydantic import BaseModel

class VersionChange(BaseModel):
    from_version: str
    to_version: str
    
    @property
    def is_major_dump(self):
        """Return True if the major version of the library increased from source to target versions."""
        try:
            inital_major = int(self.from_version.split(".")[0])
            final_major = int(self.to_version.split(".")[0])
            
            return final_major > inital_major
        except (ValueError, IndexError):
            return False