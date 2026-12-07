"""Project-wide enums for the psy-growth-memory MVP.

The enums stay explicit on purpose. This project handles reflective and
psychological memory, so using named values is safer than passing raw strings
through the codebase.
"""

from enum import Enum


class StrEnum(str, Enum):
    """Small local replacement for Python 3.11's StrEnum behavior."""

    def __str__(self) -> str:
        return self.value


class MemoryType(StrEnum):
    """Top-level memory node types used by the graph."""

    EVENT = "event"
    PERSON = "person"
    USER_DYNAMICS_PROFILE = "user_dynamics_profile"
    DIALOGUE_INSIGHT = "dialogue_insight"
    ANSWER = "answer"
    PATTERN_BELIEF = "pattern_belief"
    RESOURCE = "resource"
    BASIC_FACT = "basic_fact"
    EDGE = "edge"


class MemoryOrigin(StrEnum):
    """Where a memory value first came from."""

    EXPLICIT_USER = "explicit_user"
    SYSTEM_EXTRACTED = "system_extracted"
    SYSTEM_INFERRED = "system_inferred"
    LEGACY = "legacy"


class VerificationStatus(StrEnum):
    """Whether the user has reviewed a memory value."""

    UNREVIEWED = "unreviewed"
    USER_CONFIRMED = "user_confirmed"
    USER_CORRECTED = "user_corrected"
    REJECTED = "rejected"


class WritePolicy(StrEnum):
    """How a field or relation is allowed to enter long-term memory."""

    AUTO = "auto"
    AUTO_LOW_CONFIDENCE = "auto_low_confidence"
    PROPOSE_THEN_CONFIRM = "propose_then_confirm"
    USER_CONFIRMED_ONLY = "user_confirmed_only"
    SYSTEM_ONLY = "system_only"
    USER_FEEDBACK = "user_feedback"


class EventStatus(StrEnum):
    """Lifecycle states for EventMemory."""

    # New-store lifecycle.  The older draft/enriching/archived values remain
    # readable so existing databases can be opened without a migration.
    PENDING = "pending"
    NEEDS_REVIEW = "needs_review"
    DRAFT = "draft"
    ENRICHING = "enriching"
    ACTIVE = "active"
    REVISED = "revised"
    RETIRED = "retired"
    ARCHIVED = "archived"
    DISCARDED = "discarded"


class SensitivityLevel(StrEnum):
    """How carefully a memory should be retrieved or displayed."""

    NORMAL = "normal"
    SENSITIVE = "sensitive"
    TRAUMA = "trauma"


class ImportanceLevel(StrEnum):
    """How much long-term weight an event may carry."""

    NORMAL = "normal"
    IMPACT = "impact"
    MILESTONE = "milestone"
    DECISION = "decision"
    TRAUMA_RELATED = "trauma_related"


class SourceType(StrEnum):
    """Where an event or insight came from."""

    DIARY = "diary"
    VOICE = "voice"
    CHAT = "chat"
    THERAPY_REVIEW = "therapy_review"
    MANUAL = "manual"


class EmotionCategory(StrEnum):
    """Coarse emotion categories used by the user dynamics profile."""

    ANXIETY = "anxiety"
    SHAME = "shame"
    SADNESS = "sadness"
    ANGER = "anger"
    FEAR = "fear"
    LONELINESS = "loneliness"
    JOY = "joy"
    NUMBNESS = "numbness"
    OTHER = "other"


class AnswerScope(StrEnum):
    """The scope where an answer-like insight may apply."""

    SINGLE_EVENT = "single_event"
    REPEATED_PATTERN = "repeated_pattern"
    RELATIONSHIP = "relationship"
    CAREER = "career"
    SELF_WORTH = "self_worth"
    BODY_REGULATION = "body_regulation"


class AnswerType(StrEnum):
    """Kinds of answers or interventions the system may store."""

    REFRAME = "reframe"
    ACTION_PLAN = "action_plan"
    ACCEPTANCE = "acceptance"
    BOUNDARY = "boundary"
    VALUE_ANCHOR = "value_anchor"
    SOOTHING = "soothing"


class SchemaMode(StrEnum):
    """Event-local mode values accepted by the extraction contract."""

    VULNERABLE_CHILD = "vulnerable_child"
    ANGRY_CHILD = "angry_child"
    IMPULSIVE_CHILD = "impulsive_child"
    COMPLIANT_SURRENDERER = "compliant_surrenderer"
    DETACHED_PROTECTOR = "detached_protector"
    OVERCONTROLLER = "overcontroller"
    OVERCOMPENSATOR = "overcompensator"
    DEMANDING_CRITIC = "demanding_critic"
    PUNITIVE_CRITIC = "punitive_critic"
    HEALTHY_ADULT = "healthy_adult"
    HAPPY_CHILD = "happy_child"
    UNKNOWN = "unknown"


class CopingStyle(StrEnum):
    """Event-local coping values accepted by the extraction contract."""

    SURRENDER = "surrender"
    AVOIDANCE = "avoidance"
    OVERCOMPENSATION = "overcompensation"
    UNKNOWN = "unknown"


class AnswerStatus(StrEnum):
    """Confirmation state for answer-like content."""

    HYPOTHESIS = "hypothesis"
    TRYING = "trying"
    VALIDATED = "validated"
    REVISED = "revised"
    RETIRED = "retired"


class AnswerMemoryStatus(StrEnum):
    """Lifecycle state for an independently stored answer."""

    ACTIVE = "active"
    PENDING = "pending"
    REVISED = "revised"
    NEEDS_REVIEW = "needs_review"
    RETIRED = "retired"


class FrameworkType(StrEnum):
    """Reflective frameworks referenced by an answer or strategy."""

    CBT = "CBT"
    ACT = "ACT"
    DBT = "DBT"
    NONE = "none"


class RelationshipType(StrEnum):
    """Common relationship categories for PersonMemory."""

    IMPORTANT_UNDEFINED = "important_undefined"
    THERAPIST = "therapist"
    FRIEND = "friend"
    FAMILY = "family"
    PARTNER = "partner"
    ONLINE_FRIEND = "online_friend"
    PET = "pet"
    FICTIONAL_CHARACTER = "fictional_character"
    MENTOR = "mentor"
    COLLEAGUE = "colleague"
    OTHER = "other"


class PersonCardState(StrEnum):
    """Whether the user has explicitly saved a person card."""

    ABSENT = "absent"
    PRESENT = "present"
    LEGACY_UNKNOWN = "legacy_unknown"


class IdentityNameSource(StrEnum):
    """Where one name associated with a stable person identity came from."""

    CANONICAL = "canonical"
    CONFIRMED_ALIAS = "confirmed_alias"
    EVENT_MENTION = "event_mention"
    FORMER_CONFIRMED_ALIAS = "former_confirmed_alias"
    FORMER_CONFIRMED_CANONICAL = "former_confirmed_canonical"
    FORMER_IDENTITY_CANONICAL = "former_identity_canonical"
    LEGACY_ALIAS = "legacy_alias"
    LEGACY_CANONICAL = "legacy_canonical"


class IdentityNameTrust(StrEnum):
    """How much the name may participate in deterministic identity matching."""

    CONFIRMED = "confirmed"
    DERIVED = "derived"
    LEGACY_UNKNOWN = "legacy_unknown"


class PersonUnderstandingReviewState(StrEnum):
    """User review state for one system-generated person understanding item."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    LEGACY_UNKNOWN = "legacy_unknown"


class PersonUnderstandingLifecycleState(StrEnum):
    """Whether a person understanding item remains usable by downstream AI."""

    ACTIVE = "active"
    DISABLED = "disabled"


class PersonMentionType(StrEnum):
    """How a person-like expression functions inside one event."""

    SPECIFIC_PERSON = "specific_person"
    PRONOUN = "pronoun"
    ROLE = "role"
    GROUP = "group"
    SELF = "self"
    DREAM = "dream"
    FICTIONAL = "fictional"
    NON_PERSON = "non_person"
    UNCERTAIN = "uncertain"


class PersonEntityKind(StrEnum):
    """What kind of entity an event-local person mention refers to."""

    REAL_PERSON = "real_person"
    PET = "pet"
    DREAM_CHARACTER = "dream_character"
    FICTIONAL_CHARACTER = "fictional_character"
    UNKNOWN = "unknown"


class PersonAppearanceContext(StrEnum):
    """The narrative context in which an entity appears in this event."""

    REALITY = "reality"
    DREAM = "dream"
    FICTIONAL = "fictional"
    QUOTED = "quoted"
    UNKNOWN = "unknown"


class PersonReferenceResolution(StrEnum):
    """How confidently an event-local reference was resolved in its source."""

    EXPLICIT = "explicit"
    INFERRED = "inferred"
    UNRESOLVED = "unresolved"


class PersonMentionResolutionStatus(StrEnum):
    """Local resolution state for one event-level mention."""

    UNRESOLVED = "unresolved"
    AUTO_LINKED = "auto_linked"
    SUGGESTED_MERGE = "suggested_merge"
    CONFIRMED_LINK = "confirmed_link"
    CONFIRMED_NEW = "confirmed_new"
    SUPPRESSED = "suppressed"
    REJECTED = "rejected"
    RETIRED = "retired"


class PersonIdentityCandidateKind(StrEnum):
    """Why a group of mentions is shown in the identity review queue."""

    EXACT_ALIAS = "exact_alias"
    LIKELY_SAME = "likely_same"
    AMBIGUOUS = "ambiguous"
    LIKELY_NEW = "likely_new"
    INSUFFICIENT_INFORMATION = "insufficient_information"


class PersonIdentityCandidateStatus(StrEnum):
    """Review state for an identity candidate."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DEFERRED = "deferred"
    SUPPRESSED = "suppressed"


class PersonIdentityCandidateReviewAction(StrEnum):
    """Append-only actions recorded for one identity-candidate command."""

    DEFER = "defer"
    REOPEN = "reopen"
    SUPPRESS = "suppress"
    LINK_EXISTING = "link_existing"
    CREATE_PERSON = "create_person"
    REOPEN_IDENTITY = "reopen_identity"


class IdentityPostprocessJobStatus(StrEnum):
    """Durable lifecycle for event-scoped person identity post-processing."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class PersonRoleDomain(StrEnum):
    """Coarse role family emitted optionally by extraction, then refined locally."""

    FAMILY = "family"
    INTIMATE = "intimate"
    SOCIAL = "social"
    EDUCATION = "education"
    WORK = "work"
    CARE_SUPPORT = "care_support"
    SERVICE_INSTITUTION = "service_institution"
    PUBLIC_SYMBOLIC = "public_symbolic"
    OTHER = "other"
    UNKNOWN = "unknown"


class PersonRoleLabel(StrEnum):
    """Controlled, composable roles of a person relative to the user."""

    MOTHER = "mother"
    FATHER = "father"
    PARENT_UNSPECIFIED = "parent_unspecified"
    STEPMOTHER = "stepmother"
    STEPFATHER = "stepfather"
    STEPPARENT_UNSPECIFIED = "stepparent_unspecified"
    ADOPTIVE_MOTHER = "adoptive_mother"
    ADOPTIVE_FATHER = "adoptive_father"
    ADOPTIVE_PARENT_UNSPECIFIED = "adoptive_parent_unspecified"
    GUARDIAN = "guardian"
    OLDER_SISTER = "older_sister"
    YOUNGER_SISTER = "younger_sister"
    SISTER_UNSPECIFIED = "sister_unspecified"
    OLDER_BROTHER = "older_brother"
    YOUNGER_BROTHER = "younger_brother"
    BROTHER_UNSPECIFIED = "brother_unspecified"
    SIBLING_UNSPECIFIED = "sibling_unspecified"
    DAUGHTER = "daughter"
    SON = "son"
    CHILD_UNSPECIFIED = "child_unspecified"
    GRANDMOTHER = "grandmother"
    GRANDFATHER = "grandfather"
    GRANDPARENT_UNSPECIFIED = "grandparent_unspecified"
    GRANDDAUGHTER = "granddaughter"
    GRANDSON = "grandson"
    GRANDCHILD_UNSPECIFIED = "grandchild_unspecified"
    AUNT = "aunt"
    UNCLE = "uncle"
    COUSIN = "cousin"
    NIECE = "niece"
    NEPHEW = "nephew"
    PARENT_IN_LAW = "parent_in_law"
    SIBLING_IN_LAW = "sibling_in_law"
    CHILD_IN_LAW = "child_in_law"
    EXTENDED_FAMILY_OTHER = "extended_family_other"
    SPOUSE = "spouse"
    COMMITTED_PARTNER = "committed_partner"
    DATING_PARTNER = "dating_partner"
    ROMANTIC_INTEREST = "romantic_interest"
    AMBIGUOUS_INTIMATE_CONNECTION = "ambiguous_intimate_connection"
    CLOSE_FRIEND = "close_friend"
    FRIEND = "friend"
    ONLINE_FRIEND = "online_friend"
    ACQUAINTANCE = "acquaintance"
    ROOMMATE = "roommate"
    NEIGHBOR = "neighbor"
    COMMUNITY_PEER = "community_peer"
    TEACHER = "teacher"
    ACADEMIC_ADVISOR = "academic_advisor"
    MENTOR = "mentor"
    TUTOR = "tutor"
    CLASSMATE = "classmate"
    SCHOOLMATE = "schoolmate"
    STUDENT = "student"
    MENTEE = "mentee"
    DIRECT_MANAGER = "direct_manager"
    SKIP_LEVEL_MANAGER = "skip_level_manager"
    COLLEAGUE = "colleague"
    DIRECT_REPORT = "direct_report"
    COLLABORATOR = "collaborator"
    BUSINESS_PARTNER = "business_partner"
    CLIENT = "client"
    CUSTOMER = "customer"
    RECRUITER = "recruiter"
    INTERVIEWER = "interviewer"
    INVESTOR = "investor"
    VENDOR_OR_CONTRACTOR = "vendor_or_contractor"
    THERAPIST = "therapist"
    COUNSELOR = "counselor"
    PSYCHIATRIST = "psychiatrist"
    MEDICAL_DOCTOR = "medical_doctor"
    NURSE = "nurse"
    COACH = "coach"
    SOCIAL_WORKER = "social_worker"
    CAREGIVER = "caregiver"
    PEER_SUPPORT_MEMBER = "peer_support_member"
    SUPPORT_GROUP_FACILITATOR = "support_group_facilitator"
    LANDLORD = "landlord"
    TENANT = "tenant"
    LEGAL_PROFESSIONAL = "legal_professional"
    GOVERNMENT_STAFF = "government_staff"
    POLICE_OFFICER = "police_officer"
    DRIVER = "driver"
    DELIVERY_WORKER = "delivery_worker"
    DOMESTIC_WORKER = "domestic_worker"
    SERVICE_PROVIDER = "service_provider"
    PUBLIC_FIGURE = "public_figure"
    AUTHOR_OR_CREATOR = "author_or_creator"
    INFLUENCER = "influencer"
    RELIGIOUS_OR_SPIRITUAL_FIGURE = "religious_or_spiritual_figure"
    FICTIONAL_CHARACTER = "fictional_character"
    DREAM_CHARACTER = "dream_character"
    PET = "pet"
    IMPORTANT_PERSON_UNDEFINED = "important_person_undefined"
    OTHER_CUSTOM = "other_custom"


class EmotionalTone(StrEnum):
    """Common emotional tones in an important relationship."""

    INTIMATE = "intimate"
    AMBIVALENT = "ambivalent"
    ADMIRING = "admiring"
    AUTHORITY_FEAR = "authority_fear"
    SAFE = "safe"
    TENSE = "tense"
    DISTANT = "distant"
    OTHER = "other"


class RelationshipResponse(StrEnum):
    """Typical responses when the user feels pressure in relationships."""

    WITHDRAW = "withdraw"
    EXPLAIN_MORE = "explain_more"
    PLEASE = "please"
    ATTACK_SELF = "attack_self"
    SEEK_REASSURANCE = "seek_reassurance"
    PROTEST = "protest"
    FREEZE = "freeze"
    OTHER = "other"


class PersonStatus(StrEnum):
    """Lifecycle states for PersonMemory."""

    ACTIVE = "active"
    MERGED = "merged"
    ARCHIVED = "archived"
    IGNORED = "ignored"


class PersonArchiveReason(StrEnum):
    """Why a person node was archived without deleting its audit history."""

    IDENTITY_REOPENED_WITHOUT_EVIDENCE = "identity_reopened_without_evidence"
    IDENTITY_REASSIGNED_WITHOUT_EVIDENCE = "identity_reassigned_without_evidence"
    USER_RETIRED = "user_retired"


class DialogueInsightStatus(StrEnum):
    """Temporary insight states before or after promotion."""

    PENDING = "pending"
    EDITING = "editing"
    ACCEPTED = "accepted"
    PROMOTED = "promoted"
    RETIRED = "retired"
    DISCARDED = "discarded"


class InsightDecision(StrEnum):
    """A user's direct response to a proposed dialogue insight."""

    YES = "yes"
    NO = "no"


class InsightReviewAction(StrEnum):
    """Append-only actions accepted by the candidate review command."""

    CONFIRM = "confirm"
    CORRECT = "correct"
    REJECT = "reject"
    RETIRE = "retire"
    REOPEN = "reopen"
    RESTORE_TO_PENDING = "restore_to_pending"
    DEFER = "defer"


class ResourceEffectReviewAction(StrEnum):
    """Append-only actions for a resource effect judgement."""

    CONFIRM = "confirm"
    CORRECT = "correct"
    REJUDGE = "rejudge"


class PatternResourceReviewAction(StrEnum):
    """Append-only actions for confirming a pattern/resource relation."""

    CONFIRM = "confirm"
    CORRECT = "correct"
    REJECT = "reject"
    RETIRE = "retire"
    REOPEN = "reopen"


class AnswerReviewAction(StrEnum):
    """Append-only actions accepted by the answer review command."""

    CONFIRM = "confirm"
    CORRECT = "correct"
    REJECT = "reject"
    RETIRE = "retire"
    RESTORE_TO_PENDING = "restore_to_pending"


class PatternCandidateReviewAction(StrEnum):
    """Audit actions for cross-event pattern candidates."""

    PROPOSED = "proposed"
    REPROPOSED = "reproposed"
    REJECTED = "rejected"
    CONFIRMED = "confirmed"


class InsightPayloadKind(StrEnum):
    """What kind of long-term write a DialogueInsight might become."""

    MEANING = "meaning"
    PATTERN = "pattern"
    BELIEF = "belief"
    ANSWER = "answer"
    EMOTION_CHAIN = "emotion_chain"
    PERSON_ALIAS = "person_alias"
    RESOURCE = "resource"
    EDGE = "edge"
    SCHEMA_SIGNAL = "schema_signal"
    SCHEMA_MODE_SIGNAL = "schema_mode_signal"
    USER_PROFILE_FIELD = "user_profile_field"


class PromotionTarget(StrEnum):
    """Where a confirmed DialogueInsight can be promoted."""

    EVENT_FIELD = "event_field"
    PERSON_ALIAS = "person_alias"
    USER_PROFILE_FIELD = "user_profile_field"
    PATTERN_BELIEF = "pattern_belief"
    RESOURCE = "resource"
    EDGE = "edge"


class RiskLevel(StrEnum):
    """Simple safety risk levels for temporary insights and retrieval."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRISIS = "crisis"


class PatternType(StrEnum):
    """Whether a recurring pattern tends to help, harm, or stay neutral."""

    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


class PatternStatus(StrEnum):
    """Lifecycle and change states for PatternBeliefMemory."""

    STABLE = "stable"
    STUCK = "stuck"
    LOOSENING = "loosening"
    DORMANT = "dormant"
    RETIRED = "retired"


class ClusteringMethod(StrEnum):
    """How a pattern candidate was grouped."""

    SCHEMA_THERAPY_BASED = "schema_therapy_based"
    FREE_CLUSTERING = "free_clustering"
    MANUAL = "manual"


class ResourceType(StrEnum):
    """Things that can help the user regulate, recover, or reflect."""

    PERSON = "person"
    ACTIVITY = "activity"
    PLACE = "place"
    PHRASE = "phrase"
    OBJECT = "object"
    ROUTINE = "routine"
    BODY_ACTION = "body_action"
    VALUE = "value"
    MEMORY = "memory"
    MUSIC = "music"
    SOUND = "sound"
    VIDEO = "video"


class ResourceStatus(StrEnum):
    """Lifecycle states for ResourceMemory."""

    ACTIVE = "active"
    RETIRED = "retired"


class ProfileSection(StrEnum):
    """Stable sections of the user dynamics profile."""

    EMOTION_DYNAMICS = "emotion_dynamics"
    RELATIONSHIP_DYNAMICS = "relationship_dynamics"
    MEANING_SYSTEM = "meaning_system"
    REGULATION_SYSTEM = "regulation_system"
    METACOGNITION_SYSTEM = "metacognition_system"


class ProfileClaimStatus(StrEnum):
    """Lifecycle state for a single profile hypothesis."""

    ACTIVE = "active"
    REVISED = "revised"
    RETIRED = "retired"


class EdgeType(StrEnum):
    """Supported graph edge types."""

    PARTICIPANT = "participant"
    ABOUT_PERSON = "about_person"
    SAME_PERSON_AS = "same_person_as"
    SAME_PATTERN = "same_pattern"
    PATTERN_INSTANCE = "pattern_instance"
    PATTERN_EVIDENCE = "pattern_evidence"
    BELIEF_EVIDENCE = "belief_evidence"
    USED_RESOURCE = "used_resource"
    RESOURCE_EFFECTIVE_IN = "resource_effective_in"
    RESOURCE_INEFFECTIVE_IN = "resource_ineffective_in"
    PATTERN_RESOURCE = "pattern_resource"
    PROFILE_EVIDENCE = "profile_evidence"
    ANSWER_EVIDENCE = "answer_evidence"
    DERIVED_FROM = "derived_from"
    REVISED_FROM = "revised_from"
    RELATED_EVENT = "related_event"
    RELATED_PATTERN = "related_pattern"
    CONFLICTS_WITH = "conflicts_with"


class EdgeStatus(StrEnum):
    """Confirmation state for graph edges."""

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    RETIRED = "retired"


class RetrievalIntent(StrEnum):
    """High-level retrieval tasks requested by the application layer."""

    CURRENT_EVENT_REVIEW = "current_event_review"
    PATTERN_RESONANCE = "pattern_resonance"
    SOOTHING = "soothing"
    THERAPY_REVIEW = "therapy_review"
    PERSON_CONTEXT = "person_context"
    GUIDED_EXPLORATION = "guided_exploration"
    RESOURCE_RECOMMENDATION = "resource_recommendation"
    PATTERN_ORGANIZATION = "pattern_organization"


class Strategy(StrEnum):
    """Application strategies for response planning."""

    HUMANISTIC_REFLECTION = "humanistic_reflection"
    CBT_REFRAME = "CBT_reframe"
    ACT_VALUES = "ACT_values"
    DBT_GROUNDING = "DBT_grounding"
    PATTERN_REFLECTION = "pattern_reflection"
    GUIDED_QUESTIONING = "guided_questioning"
    RESOURCE_ACTIVATION = "resource_activation"
    INTEGRATIVE_SUPPORT = "integrative_support"
    NO_DEEP_INTERPRETATION = "no_deep_interpretation"


class RecoverySpeed(StrEnum):
    """Approximate recovery speed in emotion dynamics."""

    SLOW = "slow"
    MEDIUM = "medium"
    FAST = "fast"


class MetacognitionLevel(StrEnum):
    """How developed the user's self-observation currently appears."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
