(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) {
    root.createPersonCardController = exported.createPersonCardController;
    root.bindGuardedPersonNavigation = exported.bindGuardedPersonNavigation;
    root.bindApplicationNavigation = exported.bindApplicationNavigation;
  }
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function clone(value) {
    if (value == null) return value;
    return JSON.parse(JSON.stringify(value));
  }

  function valuesFromPerson(person) {
    const value = person || {};
    return {
      canonical_name: value.canonical_name || "",
      aliases: [...(value.aliases || [])],
      relationship_type: value.relationship_type || null,
      role_tags: clone(value.role_tags || []),
      custom_tags: [...(value.custom_tags || [])],
      closeness: value.closeness == null ? null : Number(value.closeness),
      emotional_tones: clone(value.emotional_tones || []),
      influence_domains: clone(value.influence_domains || []),
      impact_notes: value.impact_notes || "",
    };
  }

  function serialized(value) {
    return JSON.stringify(value == null ? null : value);
  }

  function createPersonCardController(options) {
    const config = options || {};
    const saveCard = typeof config.saveCard === "function"
      ? config.saveCard
      : async () => ({ person: null });
    const requestLeaveDecision = typeof config.requestLeaveDecision === "function"
      ? config.requestLeaveDecision
      : async () => "cancel";
    const onChange = typeof config.onChange === "function" ? config.onChange : () => {};
    const toValues = typeof config.valuesFromPerson === "function"
      ? config.valuesFromPerson
      : valuesFromPerson;

    let generation = 0;
    let scopeToken = null;
    let personId = null;
    let person = null;
    let snapshotValues = null;
    let draftValues = null;
    let dirty = false;
    let conflict = null;
    let saveBusy = false;
    let savePromise = null;
    let leavePromise = null;

    function getSnapshot() {
      return {
        scopeToken,
        personId,
        person: clone(person),
        snapshotValues: clone(snapshotValues),
        draftValues: clone(draftValues),
        dirty,
        conflict: clone(conflict),
        saveBusy,
      };
    }

    function publish() {
      onChange(getSnapshot());
    }

    function invalidateAsyncOperations() {
      generation += 1;
      saveBusy = false;
      savePromise = null;
      leavePromise = null;
    }

    function load(nextPerson, initialValues) {
      const nextId = nextPerson?.id == null ? null : String(nextPerson.id);
      if (nextId && nextId === personId && dirty) {
        person = { ...clone(nextPerson), ...pickRevisionFields(person) };
        return getSnapshot();
      }
      if (nextId !== personId) invalidateAsyncOperations();
      personId = nextId;
      person = clone(nextPerson);
      snapshotValues = nextId ? clone(initialValues || toValues(nextPerson)) : null;
      draftValues = clone(snapshotValues);
      dirty = false;
      conflict = null;
      publish();
      return getSnapshot();
    }

    function pickRevisionFields(value) {
      if (!value) return {};
      return {
        ...(value.card_revision == null ? {} : { card_revision: value.card_revision }),
        ...(value.revision == null ? {} : { revision: value.revision }),
      };
    }

    function updateDraft(nextValues) {
      if (!personId) return getSnapshot();
      draftValues = clone(nextValues);
      dirty = serialized(draftValues) !== serialized(snapshotValues);
      if (!dirty) conflict = null;
      publish();
      return getSnapshot();
    }

    function discard() {
      invalidateAsyncOperations();
      draftValues = clone(snapshotValues);
      dirty = false;
      conflict = null;
      publish();
      return getSnapshot();
    }

    function setConflict(nextConflict) {
      conflict = clone(nextConflict);
      publish();
      return getSnapshot();
    }

    function resolveConflict(strategy) {
      if (!conflict) return getSnapshot();
      const latest = conflict.latest?.person || conflict.latest || null;
      if (latest && strategy === "use-latest") {
        person = clone(latest);
        snapshotValues = clone(toValues(latest));
        draftValues = clone(snapshotValues);
        dirty = false;
      } else if (latest && strategy === "keep-draft") {
        person = { ...clone(person), ...pickRevisionFields(latest) };
        dirty = serialized(draftValues) !== serialized(snapshotValues);
      }
      conflict = null;
      publish();
      return getSnapshot();
    }

    function save() {
      if (!dirty) return Promise.resolve(true);
      if (savePromise) return savePromise;
      const requestGeneration = generation;
      const requestPersonId = personId;
      const requestPerson = clone(person);
      const requestDraft = clone(draftValues);
      saveBusy = true;
      publish();
      const operation = (async () => {
        try {
          const result = await saveCard({
            personId: requestPersonId,
            person: requestPerson,
            draftValues: requestDraft,
            scopeToken,
          });
          if (requestGeneration !== generation || requestPersonId !== personId) return false;
          const savedPerson = result?.person || { ...requestPerson, ...requestDraft };
          const savedValues = clone(toValues(savedPerson));
          const draftStillMatchesRequest = serialized(draftValues) === serialized(requestDraft);
          person = clone(savedPerson);
          snapshotValues = savedValues;
          if (draftStillMatchesRequest) draftValues = clone(snapshotValues);
          dirty = serialized(draftValues) !== serialized(snapshotValues);
          conflict = null;
          return !dirty;
        } catch (error) {
          if (requestGeneration === generation && requestPersonId === personId) {
            if (error?.code === "revision_conflict" && error?.payload?.details) {
              conflict = clone(error.payload.details);
            }
          }
          return false;
        } finally {
          if (requestGeneration === generation && requestPersonId === personId) {
            saveBusy = false;
            savePromise = null;
            publish();
          }
        }
      })();
      savePromise = operation;
      return operation;
    }

    function guardNavigation() {
      if (!dirty) return Promise.resolve(true);
      if (leavePromise) return leavePromise;
      const requestGeneration = generation;
      const operation = (async () => {
        const choice = await requestLeaveDecision();
        if (requestGeneration !== generation) return false;
        if (choice === "discard") {
          discard();
          return true;
        }
        if (choice === "save") return save();
        return false;
      })();
      leavePromise = operation.finally(() => {
        if (requestGeneration === generation && leavePromise === wrapped) leavePromise = null;
      });
      const wrapped = leavePromise;
      return wrapped;
    }

    function reset(nextScopeToken) {
      invalidateAsyncOperations();
      scopeToken = nextScopeToken == null ? null : nextScopeToken;
      personId = null;
      person = null;
      snapshotValues = null;
      draftValues = null;
      dirty = false;
      conflict = null;
      publish();
      return getSnapshot();
    }

    return {
      getSnapshot,
      load,
      updateDraft,
      save,
      guardNavigation,
      discard,
      setConflict,
      resolveConflict,
      reset,
    };
  }

  function bindGuardedPersonNavigation(control, options) {
    const config = options || {};
    const listener = async (event) => {
      if (!await config.guard?.(event)) return false;
      await config.navigate?.(event);
      return true;
    };
    control.addEventListener(config.eventName || "click", listener);
    return listener;
  }

  function bindApplicationNavigation(controls, options) {
    const config = options || {};
    return Array.from(controls || []).map((control) => bindGuardedPersonNavigation(control, {
      guard: async (event) => {
        if (control.dataset?.understandingType) return false;
        const allowed = await config.guard?.(event, control);
        if (!allowed) event?.preventDefault?.();
        return allowed;
      },
      navigate: async (event) => {
        await config.beforeNavigate?.(control, event);
        if (config.navigate?.(control.dataset?.view, control, event) === false) {
          event?.preventDefault?.();
          return;
        }
        const targetId = control.dataset?.scrollTarget;
        if (!targetId) return;
        const target = config.getTarget?.(targetId);
        if (target) {
          (config.schedule || ((callback) => callback()))(
            () => target.scrollIntoView({ block: "start", behavior: "smooth" }),
          );
        }
      },
    }));
  }

  return {
    bindApplicationNavigation,
    bindGuardedPersonNavigation,
    createPersonCardController,
    valuesFromPerson,
  };
});
