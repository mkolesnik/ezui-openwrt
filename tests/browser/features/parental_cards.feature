@smoke
Feature: Parental controls
  Background:
    Given I am logged in as admin

  Scenario: All-children controls are visible and Add child allows one blank card
    When I open the parental controls page
    Then the all-children Block Schedule and Allow controls should be visible
    And the all-children status line should be visible
    When I click Add child
    Then one blank child card should appear above the add box
    When I click Add child again
    Then I should be told to save or cancel the open child first
    And I cancel the open child draft

  Scenario: Saved child controls are always visible
    When a saved child card is present
    Then child schedule and device controls should be visible directly

  Scenario: A saved child persists after reload
    When I create a disposable child with a unique name
    And I reload the parental controls page
    Then I should see my saved child card

  Scenario: Empty schedule offers an add time button
    When I open the parental controls page
    And I click Add child
    Then the new child time table should show an add time button
    When I add and remove a time row on the new child
    Then the new child time table should show an add time button
    And I cancel the open child draft

  Scenario: Random MAC device returns to known devices
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    Then the random-MAC warning should be visible before saving
    And the child should show the random-MAC device with its MAC and warning
    When I reload the parental controls page
    Then the child should show the random-MAC device with its MAC and warning
    When I remove the random-MAC device from the child
    Then the random-MAC device should be in other known devices
    When I reload the parental controls page
    Then the child should not show the random-MAC device
    And the random-MAC device should be in other known devices

  Scenario: Deleting a child returns its device without a reload
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    When I delete that child card
    Then I add a new child draft
    And the new child should include the random-MAC device
    And I cancel the open child draft

  Scenario: A child schedule applies immediately and reloads
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    And I add two schedule rows to that child
    And I reload the parental controls page
    Then the child should show two saved schedule rows

  Scenario: Renaming a saved child keeps its device and schedule
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    And I add two schedule rows to that child
    When I rename that child
    And I reload the parental controls page
    Then the renamed child should keep its device and schedule

  Scenario: All-children and quick controls reflect mode changes
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    And I remember the all-children mode
    When I set all children to block
    Then all children should be blocked
    When I set all children to allow
    Then all children should be allowed
    When I restore the all-children mode
    Then all children should match the original mode
    When I open the quick controls page
    Then quick controls should show the child and all-children controls

  Scenario: A child override updates firewall policy
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    When I set the child to block
    Then the child block policy should be in UCI
    When I set the child to allow
    Then the child allow policy should be in UCI
    When I set the child back to schedule
    Then the child schedule policy should be in UCI

  Scenario: Quick controls change child and all-children policy
    When I create a disposable child with a unique name
    And I add the random-MAC lab device to that child
    When I open the quick controls page
    And I set the quick child to block
    Then the child block policy should be in UCI
    When I set the quick child to allow
    Then the child allow policy should be in UCI
    When I set the quick child back to schedule
    Then the child schedule policy should be in UCI
    When I remember the all-children mode
    When I set all children to block
    Then all children should be blocked
    When I set all children to allow
    Then all children should be allowed
    When I restore the all-children mode
    Then all children should match the original mode
